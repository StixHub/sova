import { managed, ConnectSteps } from "./Managed";
import { useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  CheckCircle2,
  LoaderCircle,
  Monitor,
  QrCode,
  RefreshCw,
  ScanLine,
  Send,
} from "lucide-react";
import { api, count, tg } from "./api";
import { useApp } from "./ui";
import "./account.css";

type Reply = { status: string; matrix?: string[] };
const messages: Record<string, string> = {
  busy: "Вход уже начат в другой вкладке. Завершите его там или закройте её и подождите минуту.",
  expired: "Время входа истекло. Запросите новый QR-код.",
  failed: "Не удалось завершить вход. Попробуйте ещё раз.",
  two_factor:
    "Telegram запросил двухэтапную проверку. Начните вход заново в личном веб-клиенте Совы на своём компьютере. После подтверждения чаты появятся здесь.",
  wrong_owner: "Выберите на телефоне тот же аккаунт, с которого открыли Сову.",
  limited: "Telegram временно ограничил запросы. Попробуйте позже.",
  offline:
    "Не удалось связаться с Telegram. Проверьте подключение и повторите попытку.",
  revoked: "Сеанс завершён в Telegram. Подключите аккаунт заново.",
  local_only:
    "Данные удалены из Совы. Проверьте в Telegram раздел «Устройства» и завершите сеанс Sova, если он ещё активен.",
};
function challenge() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
function onPhone() {
  const platform = tg()?.platform || "";
  if (/^(ios|android|android_x)$/.test(platform)) return true;
  if (/^(tdesktop|macos)$/.test(platform)) return false;
  return (
    /iPhone|iPad|iPod|Android/i.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
}

function PhoneSteps({ pairing }: { pairing: boolean }) {
  return (
    <div className="account-steps">
      <div className={pairing ? "step-done" : ""}>
        {pairing ? (
          <CheckCircle2 size={20} aria-hidden />
        ) : (
          <Monitor size={20} aria-hidden />
        )}
        <div>
          <strong>{pairing ? "QR-код готов" : "На компьютере"}</strong>
          {!pairing && (
            <span>
              Откройте страницу подключения Совы в браузере и нажмите «Показать
              QR-код».
            </span>
          )}
        </div>
      </div>
      <div>
        <ScanLine size={20} aria-hidden />
        <div>
          <strong>На этом телефоне</strong>
          <span>
            В Telegram откройте Настройки → Устройства → Подключить устройство.
            Сканируйте код только со своего экрана.
          </span>
        </div>
      </div>
    </div>
  );
}
function QR({ matrix }: { matrix: string[] }) {
  const n = matrix.length;
  const path = matrix
    .map((row, y) =>
      [...row.matchAll(/1+/g)]
        .map(
          (m) =>
            "M" +
            m.index +
            " " +
            y +
            "h" +
            m[0].length +
            "v1h-" +
            m[0].length +
            "Z",
        )
        .join(""),
    )
    .join("");
  return (
    <svg
      className="account-qr"
      role="img"
      aria-label="QR-код для входа в Telegram"
      viewBox={"0 0 " + n + " " + n}
      shapeRendering="crispEdges"
    >
      <rect width={n} height={n} fill="white" />
      <path fill="black" d={path} />
    </svg>
  );
}

export default function AccountConnect({
  view,
}: {
  view: "sources" | "picker" | "privacy";
}) {
  const { state, go } = useApp();
  const info = state.account_catalog;
  const [flow, set] = useState<Reply>({ status: "idle" });
  const [confirm, setConfirm] = useState(false);
  const pending = useRef<string | null>(null);
  const checking = useRef<string | null>(null);
  const hideAfter = useRef<number | undefined>(undefined);
  const [secondScreen, setSecondScreen] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const initiated = useRef(false);
  const ready = info?.status === "ready";
  const linked = !!info?.linked || ready;
  const phone = onPhone();
  const waitingHere = useRef(false);
  const scanning =
    info?.status === "loading" || (!linked && flow.status === "loading");
  function stop(cancel = true) {
    const tab = pending.current;
    pending.current = null;
    window.clearTimeout(timer.current);
    window.clearTimeout(hideAfter.current);
    if (cancel && tab) void api("/account/cancel", { tab }).catch(() => {});
  }
  useEffect(() => {
    function visibility() {
      const tab = pending.current;
      if (!tab) return;
      window.clearTimeout(timer.current);
      window.clearTimeout(hideAfter.current);
      set({ status: "starting" });
      if (!document.hidden) void check(tab);
    }
    document.addEventListener("visibilitychange", visibility);
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      stop();
    };
  }, []);
  useEffect(() => {
    if (phone && view === "sources" && info && !linked)
      waitingHere.current = true;
    if (!linked) return;
    stop(false);
    if (ready && (initiated.current || waitingHere.current)) {
      initiated.current = false;
      waitingHere.current = false;
      set({ status: "idle" });
      if (view !== "picker") go("Выбор чата");
    }
  }, [linked, ready, view, go, phone, info]);
  if (
    managed &&
    (!state.connected ||
      info?.status === "revoked" ||
      (info && !linked && !scanning))
  )
    return (
      <section className="sova-connection">
        <strong>Подключите Telegram заново</strong>
        <ConnectSteps />
      </section>
    );
  if (!info || state.mode !== "personal") return null;
  async function check(tab: string, begin = false) {
    if (checking.current === tab) return;
    checking.current = tab;
    const started = performance.now();
    try {
      const data = await api<Reply>("/account/" + (begin ? "begin" : "check"), {
        tab,
      });
      if (pending.current !== tab) return;
      if (data.status === "qr" || data.status === "starting") {
        if (document.hidden) return;
        window.clearTimeout(hideAfter.current);
        if (performance.now() - started > 5000) {
          set({ status: "starting" });
          timer.current = window.setTimeout(() => void check(tab), 500);
          return;
        }
        set(data);
        hideAfter.current = window.setTimeout(() => {
          if (pending.current === tab) set({ status: "starting" });
        }, 5000);
        timer.current = window.setTimeout(() => void check(tab), 1500);
      } else {
        stop(false);
        if (data.status === "ready" || data.status === "loading") {
          set({ status: "loading" });
          window.dispatchEvent(new Event("sova:refresh"));
        } else {
          initiated.current = false;
          if (data.status === "two_factor" && view === "sources")
            waitingHere.current = true;
          set(data);
        }
      }
    } catch {
      if (pending.current === tab) {
        stop();
        initiated.current = false;
        set({ status: "offline" });
      }
    } finally {
      if (checking.current === tab) checking.current = null;
    }
  }
  function begin() {
    if (pending.current) return;
    initiated.current = true;
    const tab = challenge();
    pending.current = tab;
    set({ status: "starting" });
    void check(tab, true);
  }
  async function manage(action: "disconnect" | "refresh") {
    setConfirm(false);
    set({ status: "working" });
    try {
      const result = await api<Reply>("/account/" + action, {
        tab: challenge(),
      });
      set({
        status:
          result.status === "local_only" || result.status === "offline"
            ? result.status
            : "idle",
      });
      window.dispatchEvent(new Event("sova:refresh"));
    } catch {
      set({ status: "offline" });
    }
  }
  const msg = messages[flow.status] ?? messages[info.status];
  if (scanning && (!info.updated_at || initiated.current))
    return (
      <section className="sova-connection loading" role="status">
        <LoaderCircle className="spin" size={24} />
        <div>
          <strong>Загружаем чаты…</strong>
          <small>
            {info.count ? "Уже нашли " + count(info.count) : "Вход подтверждён"}
          </small>
        </div>
      </section>
    );
  if (linked) {
    if (view === "sources") return null;
    if (view === "picker")
      return (
        <div className="sova-catalog-count">
          {ready ? (
            <CheckCircle2 size={16} />
          ) : (
            <LoaderCircle className="spin" size={16} />
          )}
          <span>
            {scanning
              ? "Обновляем список…"
              : (msg ?? "Telegram · " + count(info.count))}
          </span>
          <button
            aria-label="Обновить список чатов"
            disabled={scanning || flow.status === "working"}
            onClick={() => void manage("refresh")}
          >
            <RefreshCw size={17} />
          </button>
        </div>
      );
    return (
      <section className="sova-connection">
        <strong>Telegram · {count(info.count)}</strong>
        <p>
          Отдельный сеанс Совы. Его также можно завершить в Telegram в разделе
          «Устройства».
        </p>
        {msg && <p role="alert">{msg}</p>}
        {confirm ? (
          <>
            <p>
              Удалить из Совы подключённые через этот сеанс чаты, их сообщения и
              связанные расписания? В Telegram сообщения останутся.
            </p>
            <button
              className="danger"
              onClick={() => void manage("disconnect")}
            >
              Завершить сеанс и удалить
            </button>
            <button className="link" onClick={() => setConfirm(false)}>
              Отмена
            </button>
          </>
        ) : (
          <button
            className="danger"
            disabled={flow.status === "working"}
            onClick={() => setConfirm(true)}
          >
            Отключить Telegram
          </button>
        )}
      </section>
    );
  }
  if (managed) return null;
  if (state.home_setup && !state.browser_session)
    return (
      <section className="sova-connection">
        <strong>Подключите Telegram на компьютере</strong>
        <p role="status">
          Откройте файл Сова.html на компьютере, где установлена Сова, и
          подтвердите вход. Чаты появятся здесь автоматически.
        </p>
        <small>Никому не пересылайте пароль, коды и QR.</small>
      </section>
    );
  if (flow.status === "qr" || flow.status === "starting")
    return (
      <section className="sova-connection pairing">
        <strong>Подключение Telegram</strong>
        {flow.matrix ? (
          <QR matrix={flow.matrix} />
        ) : (
          <div className="account-qr">
            <LoaderCircle
              className="spin"
              role="status"
              aria-label="Готовим QR-код"
            />
          </div>
        )}
        <p>
          В Telegram на телефоне откройте Настройки → Устройства → Подключить
          устройство. Отсканируйте код.
        </p>
        <small>Код обновляется сам. Не пересылайте его.</small>
        <button
          className="link"
          onClick={() => {
            initiated.current = false;
            stop();
            set({ status: "idle" });
          }}
        >
          Отменить вход
        </button>
      </section>
    );
  if (flow.status === "two_factor")
    return (
      <section className="sova-connection">
        <div className="sova-account-heading">
          <span>
            <Monitor size={19} aria-hidden />
          </span>
          <strong>Продолжите в браузере</strong>
        </div>
        <p role="status">{messages.two_factor}</p>
        <small>
          Оставьте защиту включённой. Никому не передавайте пароль и коды.
        </small>
      </section>
    );
  return (
    <section className="sova-connection">
      <div className="sova-account-heading">
        <span>
          <Send size={19} aria-hidden />
        </span>
        <strong>Ваши чаты Telegram</strong>
      </div>
      {phone ? (
        <>
          <p>
            Для первого подключения нужен второй экран. После этого выбирать
            чаты и читать сводки можно с телефона.
          </p>
          <PhoneSteps pairing={info.status === "pairing"} />
        </>
      ) : (
        <p>
          Подтвердите вход с телефона. Появятся личные чаты, группы, каналы и
          архив.
        </p>
      )}
      <p>
        Сеанс на сервере даёт доступ к аккаунту. Сова сохраняет список чатов и
        загружает историю только после выбора. От вашего имени ничего не
        отправляет.
      </p>
      {msg && <p role="alert">{msg}</p>}
      {info.status !== "pairing" && (
        <p>
          Если включён облачный пароль, подключите Telegram в личном веб-клиенте
          Совы на компьютере.
        </p>
      )}
      {phone && info.status !== "pairing" && (
        <>
          <button
            type="button"
            className="link account-secondary"
            aria-expanded={secondScreen}
            onClick={() => setSecondScreen(!secondScreen)}
          >
            Нет компьютера?
          </button>
          {secondScreen && (
            <small>
              Для подключения всех чатов одного телефона пока недостаточно. Если
              под рукой есть второй телефон с вашим Telegram, покажите код здесь
              и отсканируйте его с другого устройства.
            </small>
          )}
        </>
      )}
      {(!phone || (secondScreen && info.status !== "pairing")) && (
        <button
          className={phone ? "link account-secondary" : "primary"}
          onClick={begin}
          disabled={!state.connected || flow.status === "working"}
        >
          <QrCode size={20} aria-hidden />
          {phone ? "Показать QR на этом экране" : "Подключить Telegram"}
        </button>
      )}
      {view === "privacy" && (
        <button className="link" onClick={() => go("Источники")}>
          Источники <ArrowUpRight size={16} />
        </button>
      )}
    </section>
  );
}
