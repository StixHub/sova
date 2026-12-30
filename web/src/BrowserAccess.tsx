import { useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import { homePortal, homeSession, setupOrigin } from "./local";

const device = "http://127.0.0.1:8767";

function hex(bytes: Uint8Array) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}
export function BrowserAccess({ children }: { children: ReactNode }) {
  const [status, set] = useState<
    "opening" | "ready" | "locked" | "idle" | "local_only" | "erased"
  >("opening");
  useEffect(() => {
    function close(e: Event) {
      const reason = (e as CustomEvent).detail;
      set((current) =>
        current === "ready"
          ? reason === "idle" || reason === "local_only" || reason === "erased"
            ? reason
            : "locked"
          : current,
      );
    }
    window.addEventListener("sova:browser-closed", close);
    return () => window.removeEventListener("sova:browser-closed", close);
  }, []);
  useEffect(() => {
    let stopped = false,
      acknowledged = false;
    const peer = window.opener;
    let verifier = "";
    const finish = (ok: boolean) => {
      if (stopped) return;
      stopped = true;
      verifier = "";
      window.removeEventListener("message", receive);
      window.clearTimeout(timer);
      if (peer) window.opener = null;
      set(ok ? "ready" : "locked");
    };
    const timer = window.setTimeout(() => finish(false), 25000);
    function receive(event: MessageEvent) {
      if (
        stopped ||
        acknowledged ||
        !verifier ||
        event.origin !== device ||
        event.source !== peer
      )
        return;
      if (event.data?.type === "sova:denied") {
        finish(false);
        return;
      }
      if (event.data?.type !== "sova:approved") return;
      acknowledged = true;
      void api<{ ok: boolean; session?: string }>("/browser/login", {
        verifier,
      })
        .then((r) => {
          if (stopped) return;
          finish(
            r.ok === true &&
              (!homePortal() ||
                (typeof r.session === "string" && !!homeSession(r.session))),
          );
        })
        .catch(() => finish(false));
    }
    async function begin() {
      if (window.top !== window) {
        finish(false);
        return;
      }
      if (setupOrigin()) {
        const match = /^#enter=([a-f0-9]{64})$/.exec(location.hash);
        if (match) {
          history.replaceState(null, "", "/connect");
          homeSession("");
          const reply = await api<{ ok: boolean; session: string }>(
            "/browser/login",
            { verifier: match[1] },
          );
          if (!stopped)
            finish(
              reply.ok === true &&
                typeof reply.session === "string" &&
                !!homeSession(reply.session),
            );
          return;
        }
      }
      if (!peer || setupOrigin()) {
        await api("/state");
        finish(true);
        return;
      }
      const value = hex(crypto.getRandomValues(new Uint8Array(32)));
      const digest = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(value),
      );
      if (stopped) return;
      verifier = value;
      window.addEventListener("message", receive);
      peer.postMessage(
        { type: "sova:browser", challenge: hex(new Uint8Array(digest)) },
        device,
      );
    }
    void begin().catch(() => finish(false));
    return () => {
      stopped = true;
      window.removeEventListener("message", receive);
      window.clearTimeout(timer);
      verifier = "";
    };
  }, []);
  if (status === "ready") return <>{children}</>;
  return (
    <main className="center browser-entry">
      <img width="88" height="88" src="/sova.jpg" alt="" />
      {status === "erased" ? (
        <>
          <h1>Архив Совы очищен</h1>
          <p>
            Папки, диалоги и расписания удалены. Сообщения в Telegram и
            резервные копии сохранятся. Проверьте раздел «Устройства» в Telegram
            и завершите сеанс Совы, если он ещё активен.
          </p>
          <p>
            Для нового входа откройте свежий файл запуска Совы. Ключи
            подключений остались на этой машине.
          </p>
        </>
      ) : status === "idle" || status === "local_only" ? (
        <>
          <h1>Telegram отключён</h1>
          <p>
            Сова прекратила чтение и удалила локальные копии чатов этого
            подключения.
          </p>
          {setupOrigin() && (
            <button
              className="primary"
              onClick={() => location.replace(setupOrigin() + "/connect")}
            >
              Подключить снова
            </button>
          )}
          {status === "local_only" && (
            <p role="alert">
              Завершить сеанс на стороне Telegram не удалось. В Telegram
              откройте «Настройки» → «Устройства» и завершите сеанс Совы.
            </p>
          )}
        </>
      ) : status === "locked" ? (
        <>
          <h1>Вход в Сову</h1>
          <p>
            {setupOrigin()
              ? "Запустите скрипт Совы с командой open. При ручном запуске через Docker Compose заново скопируйте и откройте Sova.html."
              : (homePortal()
                  ? "Откройте файл Сова.html на своём компьютере."
                  : "Вернитесь на страницу подключения Совы на своём компьютере.") +
                " Если аккаунт уже подключён, нажмите «Выбрать чаты»."}
          </p>
          {setupOrigin() && (
            <button
              className="primary"
              onClick={() => location.replace(setupOrigin() + "/connect")}
            >
              Вернуться к подключению
            </button>
          )}
          <p>Эта страница не запрашивает пароль или коды.</p>
        </>
      ) : (
        <p role="status">Открываем ваши чаты…</p>
      )}
    </main>
  );
}
