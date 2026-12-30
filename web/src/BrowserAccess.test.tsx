import { afterEach, beforeEach, it, expect, vi } from "vitest";
import { render, screen, cleanup, act, waitFor } from "@testing-library/react";
import { BrowserAccess } from "./BrowserAccess";

const device = "http://127.0.0.1:8767";
const postMessage = vi.fn();
const opener = { postMessage };
const requests = vi.fn();
function notify(origin: string, source: unknown, type = "sova:approved") {
  const message = new MessageEvent("message", { origin, data: { type } });
  Object.defineProperty(message, "source", { value: source });
  window.dispatchEvent(message);
}
beforeEach(() => {
  vi.stubGlobal("crypto", {
    getRandomValues: (v: Uint8Array) => v.fill(12),
    subtle: { digest: async () => new Uint8Array(32).fill(34).buffer },
  });
  vi.stubGlobal("fetch", requests);
  vi.stubGlobal("opener", opener);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});
it("never authorizes through a link by itself", async () => {
  vi.stubGlobal("opener", null);
  requests.mockResolvedValue(Response.json({}, { status: 401 }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await screen.findByText("Вход в Сову");
  expect(requests.mock.calls.map((x) => x[0])).toEqual(["/api/state"]);
  expect(screen.queryByText("TEST")).toBeNull();
  expect(document.querySelector("input")).toBeNull();
});
it("accepts only an approval from the opening operator window and sends the verifier once", async () => {
  requests.mockResolvedValue(Response.json({ ok: true }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  const [challenge, target] = postMessage.mock.calls[0];
  expect(target).toBe(device);
  expect(challenge).toEqual({
    type: "sova:browser",
    challenge: expect.stringMatching(/^[a-f0-9]{64}$/),
  });
  act(() => {
    notify(device, {});
    notify("http://127.0.0.1:8766", opener);
    notify("https://evil.invalid", opener);
    notify(device, opener, "bogus");
  });
  expect(requests).not.toHaveBeenCalled();
  act(() => {
    notify(device, opener);
    notify(device, opener);
  });
  await screen.findByText("TEST");
  expect(requests).toHaveBeenCalledTimes(1);
  const [url, args] = requests.mock.calls[0];
  expect(url).toBe("/api/browser/login");
  const verifier = JSON.parse(args.body).verifier;
  expect(verifier).toMatch(/^[a-f0-9]{64}$/);
  expect(verifier).not.toBe(challenge.challenge);
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});
it("fails closed after a rejected request", async () => {
  requests.mockResolvedValue(Response.json({}, { status: 403 }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  act(() => notify(device, opener));
  await screen.findByText("Вход в Сову");
  expect(screen.queryByText("TEST")).toBeNull();
  expect(requests).toHaveBeenCalledTimes(1);
});

it("keeps a self-hosted web session on its own loopback port and drops it on logout", async () => {
  vi.stubGlobal("location", new URL("http://127.0.0.1:8768/connect"));
  const token = "K".repeat(43);
  requests.mockResolvedValueOnce(Response.json({ ok: true, session: token }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  act(() => notify(device, opener));
  await screen.findByText("TEST");
  const { api } = await import("./api");
  requests.mockImplementation(async () => Response.json({ ok: true }));
  await api("/state");
  expect(requests.mock.calls.at(-1)?.[1].credentials).toBe("omit");
  expect(requests.mock.calls.at(-1)?.[1].headers["X-Sova-Browser"]).toBe(token);
  vi.stubGlobal("location", new URL("https://portal.example.test/connect"));
  await api("/state");
  expect(
    requests.mock.calls.at(-1)?.[1].headers["X-Sova-Browser"],
  ).toBeUndefined();
  vi.stubGlobal("location", new URL("http://127.0.0.1:8768/connect"));
  await api("/browser/logout", {});
  await api("/state");
  expect(
    requests.mock.calls.at(-1)?.[1].headers["X-Sova-Browser"],
  ).toBeUndefined();
  expect(sessionStorage.length).toBe(0);
  expect(localStorage.length).toBe(0);
});

it("does not accept an invalid session on the home portal", async () => {
  vi.stubGlobal("location", new URL("http://127.0.0.1:8768/connect"));
  requests.mockResolvedValueOnce(Response.json({ ok: true, session: "bad" }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
  act(() => notify(device, opener));
  await screen.findByText("Вход в Сову");
  expect(screen.queryByText("TEST")).toBeNull();
  expect(sessionStorage.length).toBe(0);
});

it.each(["idle", "local_only", "offline", "busy"])(
  "clears the home tab only after a confirmed disconnect (%s)",
  async (status) => {
    vi.stubGlobal("location", new URL("http://127.0.0.1:8768/connect"));
    const token = "Z".repeat(43);
    requests.mockResolvedValueOnce(Response.json({ ok: true, session: token }));
    render(
      <BrowserAccess>
        <p>TEST</p>
      </BrowserAccess>,
    );
    await waitFor(() => expect(postMessage).toHaveBeenCalledTimes(1));
    act(() => notify(device, opener));
    await screen.findByText("TEST");
    const { api } = await import("./api");
    requests.mockResolvedValueOnce(Response.json({ status }));
    await act(async () => {
      await api("/account/disconnect", { tab: "1".repeat(32) });
    });
    if (status === "busy" || status === "offline") {
      expect(screen.getByText("TEST")).toBeTruthy();
      expect(sessionStorage.getItem("sova-home")).toBe(token);
    } else {
      expect(screen.queryByText("TEST")).toBeNull();
      expect(sessionStorage.getItem("sova-home")).toBeNull();
      expect(screen.getByText("Telegram отключён")).toBeTruthy();
      if (status === "local_only")
        expect(screen.getByText(/Устройства/)).toBeTruthy();
    }
    sessionStorage.clear();
  },
);
it("closes a browser-only page when a previously active session expires", async () => {
  vi.stubGlobal("location", new URL("https://portal.example.test/connect"));
  vi.stubGlobal("opener", null);
  requests.mockResolvedValueOnce(Response.json({ browser_session: true }));
  render(
    <BrowserAccess>
      <p>TEST</p>
    </BrowserAccess>,
  );
  await screen.findByText("TEST");
  const { api } = await import("./api");
  requests.mockResolvedValueOnce(Response.json({}, { status: 401 }));
  await act(async () => {
    await expect(api("/state")).rejects.toMatchObject({ status: 401 });
  });
  expect(screen.queryByText("TEST")).toBeNull();
  expect(screen.getByText("Вход в Сову")).toBeTruthy();
  expect(screen.queryByText(/бот/)).toBeNull();
});

it("trades the single-use setup fragment on a configured port without a popup", async () => {
  const marker = document.createElement("meta");
  marker.name = "sova-setup";
  marker.content = "18777";
  document.head.append(marker);
  const replace = vi
    .spyOn(history, "replaceState")
    .mockImplementation(() => {});
  try {
    const value = "a".repeat(64);
    vi.stubGlobal(
      "location",
      new URL("http://127.0.0.1:18778/connect#enter=" + value),
    );
    vi.stubGlobal("opener", null);
    const token = "t".repeat(43);
    requests.mockResolvedValueOnce(Response.json({ ok: true, session: token }));
    render(<BrowserAccess>Готово</BrowserAccess>);
    await screen.findByText("Готово");
    expect(replace).toHaveBeenCalledWith(null, "", "/connect");
    expect(requests.mock.calls[0][0]).toBe("/api/browser/login");
    expect(JSON.parse(requests.mock.calls[0][1].body)).toEqual({
      verifier: value,
    });
    expect(sessionStorage.getItem("sova-home")).toBe(token);
    expect(postMessage).not.toHaveBeenCalled();
  } finally {
    marker.remove();
    replace.mockRestore();
  }
});
