export function setupOrigin() {
  const port = document.querySelector<HTMLMetaElement>(
    'meta[name="sova-setup"]',
  )?.content;
  if (
    location.protocol !== "http:" ||
    location.hostname !== "127.0.0.1" ||
    location.pathname !== "/connect" ||
    !port ||
    !/^[1-9]\d{3,4}$/.test(port) ||
    Number(port) < 1024 ||
    Number(port) > 65535 ||
    port === location.port
  )
    return "";
  return "http://127.0.0.1:" + port;
}

export const homePortal = () =>
  (location.origin === "http://127.0.0.1:8768" || !!setupOrigin()) &&
  location.pathname === "/connect";

export function homeSession(token?: string) {
  const key = "sova-home";
  if (!homePortal()) return null;
  if (token !== undefined) {
    if (/^[A-Za-z0-9_-]{43}$/.test(token)) sessionStorage.setItem(key, token);
    else sessionStorage.removeItem(key);
  }
  const value = sessionStorage.getItem(key);
  return value && /^[A-Za-z0-9_-]{43}$/.test(value) ? value : null;
}
