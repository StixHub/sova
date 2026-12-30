import { managedLogin } from "./managed";
import { wizard } from "./setup";
const managed = import.meta.env.MODE === "managed";
let initialGrant = location.hash.slice(1);
history.replaceState(null, "", managed ? location.pathname : "/connect");
const home = !managed && document.documentElement.dataset.home === "true";
const portal = managed
  ? location.origin
  : import.meta.env.MODE === "standalone" || home
    ? "http://127.0.0.1:8768"
    : import.meta.env.VITE_SOVA_PAIRING_ORIGIN || location.origin;
const get = <T extends HTMLElement = HTMLElement>(name: string) =>
  document.getElementById(name) as T;
const btn = (name: string) => get<HTMLButtonElement>(name);
const field = get<HTMLInputElement>("value");
const qr = get<HTMLCanvasElement>("qr");
const surface = qr.getContext("2d", { alpha: false })!;
const messages: Record<string, string> = {
  expired: "Время подтверждения истекло. Начните вход заново.",
  limited: "Telegram временно ограничил вход. Повторите попытку позже.",
  busy: "Вход уже начат в другой вкладке. Завершите его там или закройте её и подождите полминуты.",
  offline: home
    ? "Нет связи с локальной Совой. Проверьте, запущен ли Docker."
    : "Не удалось связаться с вашим сервером. Проверьте подключение и повторите попытку.",
  wrong_owner:
    "На телефоне выбран другой аккаунт. В Telegram переключитесь на аккаунт владельца Совы.",
  failed: "Telegram не подтвердил подключение. Попробуйте ещё раз.",
  worker:
    "Проверка на этом устройстве недоступна. Обновите браузер и начните вход заново.",
};
let tab = "";
let flow = "";
let attempt = "";
let challenge: unknown;
let timer = 0,
  clearAt = 0,
  polling = 0,
  launchTimer = 0;
let state = "";
let worker: Worker | undefined;
let portalTab: Window | null = null;
let checking = false;
let settings = false;
let loadingSetup = false;
// A cancelled begin may still return a live pipe. Close it before retrying.
let pendingLogin = Promise.resolve();

class Failure extends Error {}
async function call(action: string, body: object = {}, leaving = false) {
  const result = await fetch("/private/" + action, {
    method: "POST",
    body: JSON.stringify(body),
    credentials: managed ? "same-origin" : "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    headers: { "Content-Type": "application/json", "X-Sova-Tab": tab },
    keepalive: leaving,
    signal: AbortSignal.timeout(16000),
  });
  if (managed && result.status === 429) throw new Failure("throttled");
  if (result.status === 401 || result.status === 403)
    throw new Failure("locked");
  const reply = await result.json();
  if (!result.ok) throw new Failure(reply.status);
  return reply;
}
function clearImage() {
  window.clearTimeout(clearAt);
  surface.clearRect(0, 0, qr.width, qr.height);
  qr.hidden = true;
  get("loading").hidden = false;
}
function discard() {
  field.value = "";
  field.type = "password";
  field.disabled = false;
  btn("eye").setAttribute("aria-pressed", "false");
  btn("eye").setAttribute("aria-label", "Показать пароль");
  btn("confirm").disabled = true;
  btn("confirm").textContent = "Подтвердить";
  get("retry").hidden = true;
  worker?.terminate();
  worker = undefined;
  challenge = undefined;
  attempt = "";
}
function view(id: string, title: string, text = "") {
  if (state !== id) {
    if (id !== "verify") discard();
    clearImage();
    state = id;
    for (const name of ["welcome", "scan", "verify", "linked"])
      get(name).hidden = name !== id;
    get("done").hidden = id !== "linked";
    document.querySelector<HTMLElement>(".hero")!.hidden = id === "scan";
    btn("again").hidden = id !== "error";
    btn("cancel").hidden = id !== "scan" && id !== "verify";
    btn("leave").hidden = id === "locked";
    get("notice").hidden = true;
    setup?.reset(id);
    window.scrollTo(0, 0);
  }
  get("heading").textContent = title;
  get("lead").textContent = text;
}
function cancel(leaving = false) {
  window.clearTimeout(timer);
  polling++;
  const previous = flow;
  flow = "";
  discard();
  clearImage();
  if (previous) {
    const closing = call("cancel", { flow: previous }, leaving).then(
      () => {},
      () => {},
    );
    if (setup || managed) pendingLogin = closing;
  }
}
function welcome() {
  if (home) {
    get("disclosure").textContent =
      "Сеанс Telegram и архив останутся на этом компьютере. Завершить сеанс можно в Telegram в разделе «Устройства».";
  }
  view(
    "welcome",
    "Подключите Telegram",
    "Сканируйте QR-код телефоном, чтобы выбрать чаты для Совы.",
  );
}
function failure(e: unknown) {
  cancel();
  const status = e instanceof Failure ? e.message : "offline";
  if (
    managed &&
    ["locked", "throttled", "offline", "wrong_owner"].includes(status)
  ) {
    view(
      "error",
      "Подключение прервано",
      status === "locked"
        ? "Сеанс прерван. Повторите попытку, чтобы восстановить доступ."
        : status === "throttled"
          ? "Слишком много запросов. Повторите попытку позже."
          : status === "wrong_owner"
            ? "Выберите в Telegram аккаунт, с которого открыли бота."
            : "Нет связи с Совой. Проверьте подключение и повторите попытку.",
    );
    return;
  }
  if (status === "locked") {
    view(
      "locked",
      "Откройте Сову на этом устройстве",
      home
        ? "Ссылка для входа одноразовая. Запустите скрипт Совы с командой open. Если вы запускали Docker Compose вручную, заново скопируйте и откройте Sova.html."
        : "Вернитесь во вкладку, которую открыла ваша установка Совы. Ссылка запуска действует один раз.",
    );
  } else
    view(
      "error",
      "Не удалось подключиться",
      setup && status === "failed" && setup.canEditApp()
        ? "Telegram не подтвердил вход. Сверьте API ID и API Hash одного приложения на my.telegram.org и повторите попытку."
        : (messages[status] ?? messages.failed),
    );
}
function display(rows: string[], remaining: number) {
  if (document.hidden || remaining < 200) {
    clearImage();
    return;
  }
  const n = rows.length,
    unit = Math.floor(820 / n);
  qr.width = qr.height = unit * n;
  surface.fillStyle = "white";
  surface.fillRect(0, 0, qr.width, qr.height);
  surface.fillStyle = "black";
  for (let y = 0; y < n; y++)
    for (let x = 0; x < n; x++)
      if (rows[y][x] === "1") surface.fillRect(unit * x, unit * y, unit, unit);
  get("loading").hidden = true;
  qr.hidden = false;
  window.clearTimeout(clearAt);
  clearAt = window.setTimeout(clearImage, Math.min(remaining, 22000));
}
async function check() {
  if (!flow || worker) return;
  const token = ++polling;
  window.clearTimeout(timer);
  try {
    const time = performance.now();
    const reply = await call("poll", { flow });
    if (token !== polling) return;
    if (managed && checking && ["qr", "verify"].includes(reply.status)) {
      cancel();
      welcome();
      return;
    }
    switch (reply.status) {
      case "checking":
        break;
      case "idle":
        flow = "";
        welcome();
        return;
      case "qr":
        view("scan", "Вход по QR-коду");
        display(reply.matrix, reply.remaining - (performance.now() - time));
        break;
      case "starting":
        clearImage();
        break;
      case "verify":
        if (reply.attempt !== attempt) {
          discard();
          view(
            "verify",
            "Двухэтапная проверка",
            managed
              ? "Введите облачный пароль Telegram только на этой странице."
              : "Telegram подтвердил QR-код. Завершите вход в личном клиенте Совы.",
          );
          attempt = reply.attempt;
          challenge = reply.challenge;
          get("retry").hidden = !reply.retry;
          field.focus();
        }
        break;
      case "verifying":
        break;
      case "profile":
        if (!setup) throw new Failure("failed");
        setup.profile(reply.name);
        break;
      case "connected":
        flow = "";
        if (setup) {
          await setup.connected();
          return;
        }
        view(
          "linked",
          "Telegram подключён",
          checking
            ? "Повторно сканировать код не нужно. Перейдите к выбору источников."
            : "Сова собирает список чатов. Историю загрузим после того, как вы выберете источники.",
        );
        return;
      default:
        throw new Failure(reply.status);
    }
    timer = window.setTimeout(
      check,
      state === "verify" && !field.disabled ? 2200 : 750,
    );
  } catch (e) {
    if (token === polling) failure(e);
  }
}
async function start(statusOnly = false) {
  if (flow || state === "scan" || state === "checking") return;
  checking = statusOnly;
  if (checking) view("checking", "Проверяем подключение…");
  else view("scan", "Вход по QR-коду");
  const seq = ++polling;
  if (setup || managed) {
    pendingLogin = pendingLogin.then(() => begin(seq));
    return pendingLogin;
  }
  return begin(seq);
}
async function begin(seq: number) {
  if (seq !== polling) return;
  try {
    let r;
    for (let i = 0; i < 14 && seq === polling; i++) {
      r = await call(checking ? "status" : "begin");
      if (!setup || r.flow || r.status !== "offline") break;
      await new Promise((resolve) => window.setTimeout(resolve, 300));
    }
    if (seq !== polling) {
      if (r?.flow) await call("cancel", { flow: r.flow }).catch(() => {});
      return;
    }
    if (!/^[a-f0-9]{32}$/.test(r.flow)) throw new Failure(r.status);
    flow = r.flow;
    void check();
  } catch (e) {
    if (seq === polling) failure(e);
  }
}
function confirm() {
  if (
    !flow ||
    !challenge ||
    !attempt ||
    !field.value ||
    worker ||
    field.disabled
  )
    return;
  const seq = ++polling;
  window.clearTimeout(timer);
  field.disabled = true;
  get("retry").hidden = true;
  btn("confirm").disabled = true;
  btn("confirm").textContent = "Проверяем…";
  try {
    worker = new Worker(new URL("./proof.worker.ts", import.meta.url), {
      type: "module",
    });
    timer = window.setTimeout(() => failure(new Failure("worker")), 15000);
    worker.onerror = () => {
      if (seq === polling) failure(new Failure("worker"));
    };
    worker.onmessage = async ({ data }) => {
      if (seq !== polling) return;
      window.clearTimeout(timer);
      worker?.terminate();
      worker = undefined;
      if (
        !data ||
        !/^[a-f0-9]{512}$/.test(data.A) ||
        !/^[a-f0-9]{64}$/.test(data.M1)
      ) {
        failure(new Failure("worker"));
        return;
      }
      try {
        await call("confirm", { flow, attempt, A: data.A, M1: data.M1 });
        if (seq === polling) void check();
      } catch (e) {
        if (seq === polling) failure(e);
      }
    };
    worker.postMessage({ challenge, value: field.value });
  } catch {
    failure(new Failure("worker"));
  } finally {
    field.value = "";
  }
}
function portalError() {
  window.clearTimeout(launchTimer);
  btn("select").disabled = false;
  portalTab = null;
  get("notice").hidden = false;
  get("notice").textContent =
    "Не удалось открыть список. Разрешите открывать новую вкладку и повторите попытку.";
}
if (!managed)
  window.addEventListener("message", async (e) => {
    if (
      !portalTab ||
      e.source !== portalTab ||
      e.origin !== portal ||
      state !== "linked" ||
      e.data?.type !== "sova:browser" ||
      typeof e.data.challenge !== "string" ||
      !/^[a-f0-9]{64}$/.test(e.data.challenge)
    )
      return;
    const target = portalTab;
    portalTab = null;
    try {
      const result = await call("authorize", { challenge: e.data.challenge });
      if (result.status !== "approved" || target.closed || state !== "linked")
        throw Error();
      target.postMessage({ type: "sova:approved" }, portal);
      window.clearTimeout(launchTimer);
      btn("select").disabled = false;
    } catch {
      target.postMessage({ type: "sova:denied" }, portal);
      portalError();
    }
  });
btn("select").onclick = () => {
  if (state !== "linked" || portalTab) return;
  if (managed) return location.assign("/app?view=connect");
  get("notice").hidden = true;
  btn("select").disabled = true;
  portalTab = window.open(portal + "/connect", "_blank");
  if (!portalTab) {
    portalError();
    return;
  }
  launchTimer = window.setTimeout(portalError, 20000);
};
field.oninput = () => {
  btn("confirm").disabled = !field.value;
};
field.onkeydown = (e) => {
  if (e.key === "Enter" && !e.isComposing) {
    e.preventDefault();
    confirm();
  }
};
btn("eye").onclick = () => {
  const show = field.type === "password";
  field.type = show ? "text" : "password";
  btn("eye").setAttribute(
    "aria-label",
    show ? "Скрыть пароль" : "Показать пароль",
  );
  btn("eye").setAttribute("aria-pressed", String(show));
  field.focus();
};
btn("start").onclick = () => start();
btn("again").onclick = () => {
  if (account) void account.retry();
  else if (loadingSetup) void loadSetup().catch(failure);
  else void start(checking);
};
btn("confirm").onclick = confirm;
btn("cancel").onclick = () => {
  cancel();
  welcome();
};
btn("leave").onclick = async () => {
  if (account) return account.logout();
  cancel();
  try {
    await call("logout");
  } finally {
    sessionStorage.removeItem("sova-device");
    tab = "";
    failure(new Failure("locked"));
  }
};
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearImage();
  } else if (flow && !worker && !field.disabled) void check();
});
window.addEventListener("pagehide", () => {
  cancel(true);
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted) location.reload();
});
const published = document.documentElement.dataset.portal ?? "";
const setup =
  home && /^[1-9]\d{3,4}$/.test(published) && Number(published) <= 65535
    ? wizard(
        {
          call: async (action, data) => {
            if (action === "telegram") await pendingLogin;
            return call(action, data);
          },
          view,
          fail: failure,
          start: () => void start(),
          accept: async () => {
            if (!flow || state !== "profile") return;
            window.clearTimeout(timer);
            const seq = ++polling;
            try {
              await call("accept", { flow });
            } catch (error) {
              if (seq === polling)
                failure(
                  error instanceof Failure && error.message === "denied"
                    ? new Failure("expired")
                    : error,
                );
              return;
            }
            if (seq !== polling) return;
            view("checking", "Завершаем подключение…");
            void check();
          },
        },
        published,
      )
    : undefined;
async function claim(grant: string) {
  tab = Array.from(crypto.getRandomValues(new Uint8Array(32)), (v) =>
    v.toString(16).padStart(2, "0"),
  ).join("");
  await call("claim", { grant });
}
const account = managed
  ? managedLogin({
      view,
      claim,
      call,
      cancel,
      forget: () => {
        tab = "";
      },
      start: () => void start(true),
    })
  : undefined;
async function open() {
  const grant = initialGrant;
  initialGrant = "";
  if (account) return account.open(grant);
  if (
    !window.isSecureContext ||
    window.parent !== window ||
    location.hostname !== "127.0.0.1"
  )
    throw new Failure("locked");
  tab = sessionStorage.getItem("sova-device") || "";
  if (/^[a-zA-Z0-9_-]{43}$/.test(grant)) {
    await claim(grant);
    sessionStorage.setItem("sova-device", tab);
  }
  if (!tab) throw new Failure("locked");
  if (setup && grant === "logout") {
    sessionStorage.removeItem("sova-device");
    await call("logout");
    throw new Failure("locked");
  }
  settings = grant === "settings";
  await loadSetup();
}
async function loadSetup() {
  if (setup) {
    loadingSetup = true;
    view("loading", "Загружаем настройки…");
    const resume = await setup.begin(settings);
    if (state !== "loading") return;
    loadingSetup = false;
    if (!resume) return setup.app();
  }
  await start(true);
}
void open().catch(failure);
