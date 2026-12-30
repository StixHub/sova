// Present only on the private, locally launched administration origin.
import "./setup.css";

type Model = {
  url: string;
  name: string;
  effort: string;
  questions: boolean;
  digests: boolean;
  daily: number;
  background_daily: number;
  background: "off" | "new" | "all";
};
type Options = {
  revision: string;
  step: "telegram" | "model" | "bot" | "ready";
  telegram: boolean;
  timezone: string;
  model: Model | null;
  bot: { username: string } | null;
};
type Setup = {
  call: (action: string, data?: object) => Promise<any>;
  view: (id: string, title: string, text?: string) => void;
  start: () => void;
  fail: (error: unknown) => void;
  accept: () => Promise<void>;
};

const field = (id: string) => document.getElementById(id) as HTMLInputElement;
const button = (id: string) => document.getElementById(id) as HTMLButtonElement;
const get = (id: string) => document.getElementById(id)!;
const delay = (ms: number) =>
  new Promise((resolve) => window.setTimeout(resolve, ms));
class FieldError extends Error {
  constructor(
    readonly id: string,
    message: string,
  ) {
    super(message);
  }
}
const hints: Record<string, string> = {
  credentials: "Сервис отклонил запрос. Проверьте адрес и ключ.",
  incompatible:
    "Ответ сервиса не подходит. Проверьте название модели, поддержку Chat Completions и режима JSON.",
  limited: "Сервис временно ограничил запросы. Повторите проверку позже.",
  webhook:
    "Этот бот уже подключён к другому сервису. Создайте отдельного бота для Совы.",
  offline: "Не удалось связаться с сервисом. Проверьте адрес и подключение.",
  storage:
    "Не удалось сохранить настройки. Проверьте свободное место и права на папку Совы.",
  denied: "Настройки изменились. Обновите страницу и повторите выбор.",
  invalid: "Проверьте значения полей и дневные лимиты.",
};
const markup = `
<div id="setup-steps" hidden role="group" aria-label="Шаги настройки">
 <span>Telegram</span><span>Модель</span><span>Бот</span>
</div>
<section id="application" hidden class="wizard">
 <p class="fine">Откройте <a href="https://my.telegram.org/apps" target="_blank" rel="noopener noreferrer">my.telegram.org/apps</a> и скопируйте <b>App api_id</b> и <b>App api_hash</b> из одного приложения.</p>
 <div class="fields">
  <label>API ID<input id="app-id" inputmode="numeric" maxlength="64" placeholder="Число" autocomplete="off"></label>
  <label>API Hash<input id="app-hash" type="password" maxlength="128" autocomplete="off" placeholder="32 символа"></label>
 </div>
 <details>
  <summary>Где взять эти данные?</summary>
  <ol>
   <li>Войдите на сайт по номеру телефона. Код придёт в Telegram.</li>
   <li>Выберите <b>API development tools</b>. Если приложение уже есть, откройте его.</li>
   <li>Для нового приложения заполните <b>App title</b> и <b>Short name</b>, выберите <b>Desktop</b> и нажмите <b>Create application</b>.</li>
  </ol>
 </details>
 <p class="fine">Не передавайте API Hash другим людям. На следующем шаге понадобится Telegram на телефоне.</p>
 <button id="save-app" class="primary">Продолжить</button>
 <button id="use-app" class="text">Использовать сохранённые данные</button>
</section>
<section id="profile" hidden class="wizard">
 <p id="owner-name" dir="auto"></p>
 <p class="fine">Проверьте профиль. Только этот аккаунт сможет пользоваться установкой. История загрузится после выбора чатов.</p>
 <button id="accept-profile" class="primary">Это мой аккаунт</button>
</section>
<section id="model" hidden class="wizard">
 <p id="model-hint">Необязательно · можно подключить позже</p>
 <div class="provider-picks" role="group" aria-label="Сервер модели">
  <button id="custom">Свой API</button><button id="local">Локально</button><button id="openai">OpenAI</button>
 </div>
 <div class="fields">
  <label>Адрес API<input id="api-url" type="url" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="300" placeholder="https://…/v1"></label>
  <label>Модель<input id="model-name" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="128" placeholder="Имя модели"></label>
  <label>Ключ API<input id="model-key" type="password" autocomplete="off" maxlength="768" placeholder="Ключ провайдера"></label>
  <label>Запросов в сутки<input id="daily" type="number" inputmode="numeric" min="1" max="10000"></label>
 </div>

 <p class="fine" id="provider-tip">Подойдёт совместимый с OpenAI сервер с поддержкой JSON. Проверка отправит только тестовую фразу.</p>
 <div class="fields model-permissions" role="group" aria-label="Что разрешить модели">
    <label>Вопросы по чатам<input type="checkbox" id="questions"/></label>
    <label>Дайджесты<input type="checkbox" id="digests"/></label>
 </div>
 <details id="model-options">
  <summary>Фоновый разбор и параметры модели</summary>
  <div class="fields">
    <label>В фоне<select id="background">
      <option value="off">Выключено</option>
      <option value="new">Новые сообщения</option>
      <option value="all">Вся история</option>
    </select></label>
    <label id="background-cap">Из них в фоне<input id="background-daily" type="number" inputmode="numeric" min="1" max="10000"></label>
    <label>Рассуждение<select id="effort">
      <option value="none">По умолчанию</option><option value="low">Низкое</option>
      <option value="medium">Среднее</option><option value="high">Высокое</option>
    </select></label>
  </div>
  <p>Чтобы задавать вопросы, ждать разбора не нужно. На один ответ может уйти несколько запросов.</p>
  <p id="review-volume" hidden>За один фоновый запрос Сова проверяет до 32 коротких сообщений из одного чата или темы. На всю историю может уйти несколько дней.</p>
 </details>
 <p id="sharing" class="fine" aria-live="polite"></p>
 <button id="save-model" class="primary">Проверить и подключить</button>
 <button id="skip-model" class="text">Пропустить</button>
 <button id="cancel-model" class="text" hidden>Отмена</button>
</section>
<section id="bot" hidden class="wizard">
 <div class="fields"><label>Токен бота<input id="bot-token" type="password" maxlength="148" autocomplete="off" placeholder="От @BotFather"></label></div>
 <p class="fine">Создайте отдельного бота через <a target="_blank" rel="noopener noreferrer" href="https://t.me/BotFather">@BotFather</a> командой /newbot. Бот отвечает только владельцу. Telegram видит переписку с ботом.</p>
 <p class="fine">Без бота можно читать выпуски в Сове. Проверка токена ничего не отправит в чаты.</p>
 <button id="save-bot" class="primary">Проверить и подключить</button>
 <button id="skip-bot" class="text">Пропустить</button>
 <button id="cancel-bot" class="text" hidden>Отмена</button>
</section>
<section id="summary" class="wizard" hidden>
 <div class="fields settings">
  <button id="change-model"><span>Модель</span><span id="model-summary"></span></button>
  <button id="change-bot"><span>Бот</span><span id="bot-summary"></span></button>
 </div>
 <p id="available" class="fine"></p>
 <p id="bot-help" class="fine" hidden>Чтобы получать сообщения, откройте <a id="open-bot" target="_blank" rel="noopener noreferrer"></a> и нажмите «Запустить».</p>
 <button id="enter" class="primary">Открыть Сову</button>
</section>
<p id="setup-error" role="alert" hidden></p>
`;

export function wizard(deps: Setup, port: string) {
  const { call, view, start, fail } = deps;
  const card = document.querySelector<HTMLElement>(".card")!;
  const source = document.createElement("a");
  source.href =
    import.meta.env.VITE_SOVA_SOURCE_URL || "https://github.com/StixHub/sova";
  source.target = "_blank";
  source.rel = "noopener noreferrer";
  source.textContent = "Исходный код";
  get("context").append(" · ", source);
  card.insertAdjacentHTML("beforeend", markup);
  card.before(get("setup-steps"));
  get("profile").after(get("cancel"));
  get("welcome").insertAdjacentHTML(
    "beforeend",
    '<button id="change-app" class="text">Изменить API ID и Hash</button>',
  );
  get("again").after(
    Object.assign(document.createElement("button"), {
      id: "fix-app",
      className: "text",
      textContent: "Исправить API ID и Hash",
      hidden: true,
    }),
  );
  let config: Options;
  let busy = false;
  let editing = false;
  let first = false;
  const alert = get("setup-error");
  function clearError() {
    alert.hidden = true;
    if (alert.parentElement !== card) card.append(alert);
    const invalid = card.querySelector("[aria-invalid]");
    invalid?.removeAttribute("aria-invalid");
    invalid?.removeAttribute("aria-describedby");
  }
  card.addEventListener("input", clearError);
  function reset(next: string) {
    clearError();
    for (const node of card.querySelectorAll<HTMLElement>(".wizard"))
      node.hidden = node.id !== next;
    const steps = get("setup-steps");
    steps.hidden =
      ![
        "application",
        "welcome",
        "scan",
        "verify",
        "profile",
        "model",
        "bot",
      ].includes(next) ||
      (!!config?.step && config.step === "ready");
    const step = next === "model" ? 1 : next === "bot" ? 2 : 0;
    [...steps.children].forEach((el, i) => {
      el.toggleAttribute("data-done", i < step);
      if (i === step) el.setAttribute("aria-current", "step");
      else el.removeAttribute("aria-current");
    });
    get("fix-app").hidden = next !== "error" || config?.step !== "telegram";
    get("change-app").hidden = config?.step !== "telegram";
    if (["model", "bot", "application"].includes(next))
      document.querySelector<HTMLElement>(".hero")!.hidden = true;
    if (next === "profile") get("cancel").hidden = false;
    for (const id of ["model-key", "app-hash", "bot-token"])
      field(id).value = "";
  }
  async function action(
    id: string,
    work: () => Promise<void>,
    pending = "Проверяем…",
  ) {
    if (busy) return;
    const b = button(id),
      text = b.textContent;
    busy = true;
    b.textContent = pending;
    clearError();
    card.inert = true;
    try {
      await work();
    } catch (error) {
      const code = error instanceof Error ? error.message : "offline";
      if (code === "locked") fail(error);
      else {
        card.inert = false;
        const problem =
          error instanceof FieldError
            ? error
            : id === "save-bot" && ["credentials", "invalid"].includes(code)
              ? new FieldError(
                  "bot-token",
                  "Проверьте токен бота. Скопируйте его целиком у @BotFather.",
                )
              : null;
        alert.textContent = problem?.message ?? hints[code] ?? hints.offline;
        alert.hidden = false;
        if (problem) {
          const input = field(problem.id);
          input.closest("details")?.setAttribute("open", "");
          input.closest("label")?.after(alert);
          input.setAttribute("aria-invalid", "true");
          input.setAttribute("aria-describedby", alert.id);
          input.focus();
        } else b.focus();
        alert.scrollIntoView({ block: "nearest" });
      }
    } finally {
      busy = false;
      card.inert = false;
      b.textContent = text;
    }
  }
  async function save(route: string, values: object) {
    config = await call(route, { revision: config.revision, ...values });
  }
  function app() {
    view(
      "application",
      "Подключите Telegram",
      "Данные приложения сохранятся на этом компьютере.",
    );
    get("use-app").hidden = !config.telegram;
  }
  function updateSharing() {
    const bg = field("background").value;
    get("background-cap").hidden = bg === "off";
    get("review-volume").hidden = bg === "off";
    const share = field("questions").checked || field("digests").checked;
    const target = field("api-url").value.trim();
    const local = target.startsWith("http://host.docker.internal:");
    const reuse = !!config.model && config.model.url === target;
    const active = local
      ? "local"
      : target === "https://api.openai.com/v1"
        ? "openai"
        : "custom";
    for (const id of ["custom", "local", "openai"])
      button(id).setAttribute("aria-pressed", String(id === active));
    field("model-key").placeholder = reuse
      ? "Сохранён"
      : local
        ? "Если требуется"
        : "Ключ доступа";
    get("provider-tip").textContent = local
      ? "Укажите порт локального сервера с поддержкой JSON. Сервис должен быть доступен из Docker."
      : "Нужен API с поддержкой JSON. Проверка отправит тестовую фразу и может быть платной.";
    if (!config.model)
      button("save-model").textContent =
        share || bg !== "off"
          ? "Проверить и подключить"
          : "Проверить и сохранить";
    get("sharing").textContent =
      !share && bg === "off"
        ? "ИИ выключен. Проверка отправит только тестовую фразу без переписки."
        : (share
            ? "Для включённых функций модель получит запросы и фрагменты выбранных чатов."
            : "Вопросы и дайджесты выключены.") +
          " " +
          (bg === "off"
            ? "Фоновый разбор выключен."
            : bg === "all"
              ? "В фоне модель получит всю доступную историю выбранных чатов."
              : "В фоне модель получит новые сообщения выбранных чатов.");
  }
  function model() {
    view(
      "model",
      "Модель для Совы",
      "Выберите, с чем поможет ИИ. Архив и поиск работают и без него.",
    );
    const old = config.model;
    field("api-url").value = old?.url ?? "";
    field("model-name").value = old?.name ?? "";
    field("questions").checked = old?.questions ?? false;
    field("digests").checked = old?.digests ?? false;
    field("daily").value = String(old?.daily ?? 300);
    field("background-daily").value = String(old?.background_daily ?? 96);
    field("background").value = old?.background ?? "off";
    field("effort").value = old?.effort ?? "none";
    button("skip-model").textContent = old ? "Отключить модель" : "Пропустить";
    button("cancel-model").hidden = !config.model && config.step !== "ready";
    button("save-model").textContent = old
      ? "Применить настройки"
      : "Проверить и подключить";
    get("model-hint").hidden = !!old;
    updateSharing();
  }
  function bot() {
    view(
      "bot",
      "Бот в Telegram",
      "Бот помогает работать с архивом в Telegram. Ответы и дайджесты зависят от выбранных разрешений модели.",
    );
    button("skip-bot").textContent = config.bot
      ? "Отключить бота"
      : "Пропустить";
    button("cancel-bot").hidden = config.step !== "ready";
  }
  function summary() {
    view(
      "summary",
      first ? "Всё готово" : "Подключения",
      "Здесь можно изменить настройки в любое время.",
    );
    const model = config.model;
    const enabled =
      model && (model.questions || model.digests || model.background !== "off");
    get("model-summary").textContent = model
      ? enabled
        ? model.name
        : "ИИ выключен"
      : "Подключить";
    get("bot-summary").textContent = config.bot
      ? "@" + config.bot.username
      : "Подключить";
    get("available").textContent = enabled
      ? "Сова загружает историю только после выбора источников."
      : "Сейчас доступны архив и поиск. Включить ИИ можно позже в настройках модели.";
    get("bot-help").hidden = !config.bot;
    if (config.bot) {
      const link = get("open-bot") as HTMLAnchorElement;
      link.textContent = "@" + config.bot.username;
      link.href = "https://t.me/" + config.bot.username;
    }
    button("enter").textContent = first ? "Выбрать чаты" : "Открыть Сову";
  }
  async function enter() {
    const hex = (bytes: Uint8Array) =>
      Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    const value = hex(crypto.getRandomValues(new Uint8Array(32)));
    const challenge = hex(
      new Uint8Array(
        await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)),
      ),
    );
    for (let i = 0; i < 20; i++) {
      try {
        const response = await call("authorize", { challenge });
        if (response.status === "approved") {
          location.replace(
            "http://127.0.0.1:" + port + "/connect#enter=" + value,
          );
          return;
        }
      } catch (e) {
        if (!(e instanceof Error && e.message === "offline")) throw e;
      }
      await delay(500);
    }
    throw Error("offline");
  }
  function next() {
    if (config.step === "ready") summary();
    else if (config.step === "bot") bot();
    else model();
  }
  function profile(name: string) {
    view("profile", "Это ваш аккаунт?");
    get("owner-name").textContent = name;
  }
  button("accept-profile").onclick = () =>
    action("accept-profile", deps.accept, "Подключаем…");
  for (const id of ["fix-app", "change-app"]) button(id).onclick = app;
  button("use-app").onclick = start;
  button("save-app").onclick = () =>
    action(
      "save-app",
      async () => {
        const api_id = field("app-id").value.trim();
        const api_hash = field("app-hash").value.trim();
        if (!/^[1-9][0-9]{0,9}$/.test(api_id) || Number(api_id) >= 2 ** 31)
          throw new FieldError(
            "app-id",
            "Введите API ID от 1 до 2147483647 без пробелов и ведущих нулей.",
          );
        if (!/^[0-9a-f]{32}$/i.test(api_hash))
          throw new FieldError(
            "app-hash",
            "API Hash должен содержать 32 символа. Допустимы цифры и латинские буквы A–F.",
          );
        await save("telegram", {
          api_id,
          api_hash,
          timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
        });
        start();
      },
      "Сохраняем…",
    );
  for (const id of ["questions", "digests", "background", "api-url"])
    field(id).oninput = updateSharing;
  for (const id of ["custom", "local", "openai"])
    button(id).onclick = () => {
      field("api-url").value =
        id === "local"
          ? "http://host.docker.internal:11434/v1"
          : id === "openai"
            ? "https://api.openai.com/v1"
            : "";
      field("model-key").value = "";
      updateSharing();
      field(id === "custom" ? "api-url" : "model-name").focus();
    };
  button("save-model").onclick = () =>
    action("save-model", async () => {
      const url = field("api-url").value.trim().replace(/\/+$/, ""),
        key = field("model-key").value.trim();
      const daily = Number(field("daily").value);
      const background = field("background").value;
      const back = Number(field("background-daily").value);
      const local = url.startsWith("http://host.docker.internal:");
      const reuse = !key && config.model?.url === url;
      if ((!local && !/^https:\/\//i.test(url)) || !url.endsWith("/v1"))
        throw new FieldError(
          "api-url",
          "Укажите адрес API с путём /v1. Для внешнего сервера нужен HTTPS.",
        );
      if (!field("model-name").value.trim())
        throw new FieldError(
          "model-name",
          "Укажите название модели у провайдера.",
        );
      if (!local && !key && !reuse)
        throw new FieldError(
          "model-key",
          "Введите ключ API провайдера модели.",
        );
      if (!Number.isInteger(daily) || daily < 1 || daily > 10000)
        throw new FieldError(
          "daily",
          "Укажите целое число запросов от 1 до 10 000.",
        );
      if (
        background !== "off" &&
        (!Number.isInteger(back) || back < 1 || back > daily)
      )
        throw new FieldError(
          "background-daily",
          "Фоновый лимит входит в дневной. Укажите целое число от 1 до " +
            daily +
            ".",
        );
      await save("model", {
        url,
        key,
        name: field("model-name").value.trim(),
        reuse_key: reuse,
        effort: field("effort").value,
        questions: field("questions").checked,
        digests: field("digests").checked,
        daily,
        background,
        background_daily: background === "off" ? Math.min(96, daily) : back,
      });
      next();
    });
  button("save-bot").onclick = () =>
    action("save-bot", async () => {
      await save("bot", { token: field("bot-token").value.trim() });
      next();
    });
  for (const id of ["bot", "model"] as const) {
    button("skip-" + id).onclick = () =>
      action(
        "skip-" + id,
        async () => {
          if (
            config[id] &&
            !confirm(
              "Удалить сохранённое подключение? Его можно будет настроить заново.",
            )
          )
            return;
          await save(id, { skip: true });
          next();
        },
        "Сохраняем…",
      );
    button("change-" + id).onclick = id === "bot" ? bot : model;
    button("cancel-" + id).onclick = summary;
  }
  button("enter").onclick = () => action("enter", enter, "Открываем…");
  return {
    reset,
    app,
    profile,
    canEditApp: () => config?.step === "telegram",
    async begin(settings: boolean) {
      config = await call("setup");
      editing = settings;
      first = config.step !== "ready";
      return config.telegram;
    },
    async connected() {
      if (config.step === "ready" && !editing) {
        summary();
        await action("enter", enter, "Открываем…");
      } else next();
    },
  };
}
