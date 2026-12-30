import { createRoot } from "react-dom/client";
import App, { tg as getTelegram } from "./App";
import { brand } from "./api";
import "./style.css";

async function start() {
  document.title = brand;
  if (import.meta.env.MODE === "managed") {
    createRoot(document.getElementById("root")!).render(<App />);
    return;
  }
  if (
    import.meta.env.MODE === "standalone" &&
    location.protocol === "http:" &&
    location.pathname !== "/connect"
  ) {
    location.replace("/connect");
    return;
  }
  if (location.pathname === "/connect") {
    const { BrowserAccess } = await import("./BrowserAccess");
    createRoot(document.getElementById("root")!).render(
      <BrowserAccess>
        <App />
      </BrowserAccess>,
    );
    return;
  }
  if (
    (import.meta.env.MODE !== "standalone" || location.protocol === "https:") &&
    new URLSearchParams(location.hash.slice(1)).has("tgWebAppData")
  ) {
    await import("@twa-dev/sdk");
    const tg = getTelegram()!;
    tg.ready();
    tg.expand();
  }
  createRoot(document.getElementById("root")!).render(<App />);
}
start().catch(() => {
  document.getElementById("root")!.textContent =
    import.meta.env.MODE === "standalone" && location.protocol === "http:"
      ? "Откройте Сову заново через свежий файл входа."
      : "Откройте приложение заново из личного чата с ботом.";
});
