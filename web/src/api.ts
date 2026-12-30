import { homePortal, homeSession, setupOrigin } from "./local";
export const tg = () =>
  (
    window as Window & {
      Telegram?: { WebApp: typeof import("@twa-dev/sdk").default };
    }
  ).Telegram?.WebApp;
export function appBrand() {
  const language =
    tg()?.initDataUnsafe?.user?.language_code?.trim() || navigator.language;
  return /^en(?:[-_]|$)/i.test(language || "") ? "Sova" : "Сова";
}
export const brand = appBrand();
export type Folder = {
  id: string;
  title: string;
  source_ids: string[];
  version: string;
};
export function providerOrigin(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) &&
      !url.username &&
      !url.password
      ? url.origin
      : null;
  } catch {
    return null;
  }
}
export const topicLimit = 500;
export type Dialog = {
  username?: string;
  archived?: boolean;
  bot?: boolean;
  forum?: boolean;
  saved?: boolean;
  selected: boolean;
  selection_version: string;
  min_since: string | null;
  id: string;
  title: string;
  kind: "group" | "channel" | "private";
  topics: { id: string; title: string }[];
  allowed: boolean;
  reason: string | null;
};
export type Scope = { source_id: string; topic_ids: string[] };
export type Source = {
  live?: boolean;
  archive?: boolean;
  evidence_version?: string;
  selection_version: string;
  min_since: string | null;
  id: string;
  title: string;
  label: string;
  context: string;
  topic_ids: string[];
  since: string;
  status:
    | "loading"
    | "indexing"
    | "reviewing"
    | "ready"
    | "paused"
    | "blocked"
    | "stale"
    | "error";
  loaded: number;
  indexed: number;
  background?: {
    total: number;
    queued: number;
    complete: number;
    in_flight: number;
    retrying: number;
    retry_at: string | null;
  };
  reviewed: number;
  review_total: number | null;
  model_allowed: boolean;
  delivery_allowed: boolean;
  semantic_total: number | null;
  semantic_indexed: number | null;
  paused_at: string | null;
  retention_since: string | null;
  total: number | null;
  last_sync: string | null;
  error: string | null;
};
export type Message = {
  source_id: string;
  id: string;
  topic_id: string | null;
  source_title: string;
  author: string;
  text: string;
  sent_at: string;
  link: string | null;
};
export type Answer = {
  text: string;
  sources: Message[];
  partial: boolean;
  mode: "demo" | "ai" | "search" | "archive";
  engine?: string;
};
// A numeric label in [23][2] and an array index inside code are
// content. Only the reference ID participates in source reconciliation.
export function citationNumbers(answer: Answer) {
  const prose =
    answer.engine || answer.mode === "ai" || answer.mode === "archive"
      ? answer.text.replace(
          /^ {0,3}(`{3,}|~{3,})[^\n]*\n[\s\S]*?^ {0,3}\1[ \t]*$|(`+)[^\n]*?\2/gm,
          "",
        )
      : answer.text;
  const numbers = new Set<number>();
  for (const match of prose.matchAll(/\[([1-9]\d{0,2})\](?!\[)/g)) {
    const n = Number(match[1]);
    if (n <= answer.sources.length) numbers.add(n);
  }
  return numbers;
}

export type DigestInput = {
  title: string;
  source_ids: string[];
  days: number[];
  time: string;
  timezone: string;
  prompt: string;
  delivery: "notice" | "text" | "local";
  enabled: boolean;
};
export type Digest = DigestInput & { id: string };
export type Release = {
  id: string;
  digest_id: string;
  title: string;
  created_at: string;
  status:
    "sent" | "uncertain" | "pending" | "demo" | "local" | "failed" | "checked";
  answer: Answer;
};
export type State = {
  browser_session?: boolean;
  account_catalog?: {
    count: number;
    status:
      | "idle"
      | "pairing"
      | "revoked"
      | "loading"
      | "ready"
      | "offline"
      | "limited";
    linked?: boolean;
    retry_at?: string;
    updated_at?: string | null;
    revision?: string;
  } | null;
  conversations_version?: string;
  releases_version?: string;
  mode: "demo" | "personal";
  study_archive?: boolean;
  study_writer?: { model: string; effort?: string; origin?: string };
  home_notifications?: "off" | "start" | "ready";
  home_usage?: {
    status: string;
    review_status: string;
    worker: boolean;
    used?: number;
    limit?: number;
    background_used?: number;
    background_limit?: number;
    tokens?: number;
    missing_usage?: number;
    unconfirmed?: number;
    resets_at?: string;
    retry_at?: string | null;
    review_retry_at?: string | null;
  };
  home_scheduler?: { active: boolean; waiting: number; preparing?: number };
  home_setup?: {
    revision: string;
    timezone: string;
    bot: { username: string } | null;
    model: {
      questions: boolean;
      digests: boolean;
      background: "new" | "off" | "all";
      since?: string | null;
      daily: number;
      background_daily: number;
    } | null;
  };
  name: string;
  connected: boolean;
  model_origin: string | null;
  model_config_version: string | null;
  settings_version: string;
  embedding_model: string | null;
  folders: Folder[];
  sources: Source[];
  digests: Digest[];
  settings: {
    model_enabled: boolean;
    semantic_enabled: boolean;
    model_name: string;
    retention_days: number;
    daily_budget_usd: number;
  };
  grants: { id: string; label: string; scopes: Scope[] }[];
  now: string;
};

export function scope(s: State, sources: Source[] = s.sources) {
  return JSON.stringify([
    s.connected,
    s.mode,
    s.study_archive,
    s.settings.retention_days,
    s.model_origin,
    s.model_config_version,
    s.embedding_model,
    s.settings.model_name,
    s.settings.model_enabled,
    s.settings.semantic_enabled,
    sources.map((x) => [
      x.id,
      x.selection_version,
      x.min_since,
      x.since,
      x.topic_ids,
      x.model_allowed,
      x.archive,
      x.delivery_allowed,
      x.retention_since?.slice(0, 10),
      x.status === "blocked",
      x.status === "paused",
    ]),
  ]);
}
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}
const streamType = "application/x-ndjson";

// Drafts are disposable Markdown snapshots. Never use them as a turn or
// conversation ID. An interrupted write is retried using the same request ID.
async function readReply(response: Response, preview: (text: string) => void) {
  const reader = response.body?.getReader();
  if (!reader) throw new Error();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let rest = "";
  let final:
    { status: number; data: { detail?: string; status?: string } } | undefined;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        if (!final || rest || decoder.decode()) throw new Error();
        return final;
      }
      if (final) throw new Error();
      rest += decoder.decode(value, { stream: true });
      if (rest.length > 4 * 1024 * 1024) throw new Error();
      let end: number;
      while ((end = rest.indexOf("\n")) >= 0) {
        if (final) throw new Error();
        const frame = JSON.parse(rest.slice(0, end));
        rest = rest.slice(end + 1);
        if (frame.type === "error" && Number.isInteger(frame.status))
          final = {
            status: frame.status,
            data: {
              detail:
                frame.status === 401
                  ? "Откройте Сову заново"
                  : frame.status === 503
                    ? "Не удалось завершить ответ. Попробуйте ещё раз."
                    : "Не удалось получить ответ. Проверьте доступ и повторите вопрос.",
            },
          };
        else if (
          frame.type === "final" &&
          typeof frame.answer?.text === "string" &&
          Array.isArray(frame.answer.sources) &&
          frame.answer.conversation_id &&
          frame.answer.turn_id
        )
          final = { status: 200, data: frame.answer };
        else if (
          frame.type !== "draft" ||
          typeof frame.text !== "string" ||
          frame.text.length > 32768
        )
          throw new Error();
        else preview(frame.text);
      }
    }
  } catch (e) {
    void reader.cancel().catch(() => {});
    throw e;
  } finally {
    reader.releaseLock();
  }
}

export async function api<T = unknown>(
  path: string,
  body?: object,
  signal?: AbortSignal,
  preview?: (text: string) => void,
): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  const timeout = window.setTimeout(abort, path === "/state" ? 10000 : 60000);
  signal?.addEventListener("abort", abort, { once: true });
  try {
    const headers: Record<string, string> = {};
    if (preview) headers.Accept = streamType;
    const home = homePortal();
    const session = homeSession();
    if (session && path !== "/browser/login")
      headers["X-Sova-Browser"] = session;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch("/api" + path, {
      headers,
      signal: controller.signal,
      credentials: home ? "omit" : "same-origin",
      cache: "no-store",
      redirect: "error",
      ...(body === undefined
        ? {}
        : {
            method: "POST",
            body: JSON.stringify(body),
          }),
    });
    if (
      import.meta.env.MODE === "managed" &&
      (response.status === 401 ||
        (path === "/state" && response.status === 403))
    ) {
      window.dispatchEvent(new Event("sova:expired"));
      throw new ApiError(response.status, "Откройте Сову заново");
    }
    const { status, data } =
      preview &&
      response.ok &&
      response.headers?.get("content-type")?.split(";")[0] === streamType
        ? await readReply(response, preview)
        : { status: response.status, data: await response.json() };
    const ok = response.ok && status === response.status;
    if (
      location.pathname === "/connect" &&
      (!home || homeSession() === session)
    ) {
      const disconnected =
        ok &&
        path === "/account/disconnect" &&
        (data?.status === "idle" || data?.status === "local_only");
      if (
        status === 401 ||
        disconnected ||
        (ok && ["/browser/logout", "/erase"].includes(path))
      ) {
        if (home) homeSession("");
        window.dispatchEvent(
          new CustomEvent("sova:browser-closed", {
            detail: disconnected
              ? data.status
              : path === "/erase" && ok && setupOrigin()
                ? "erased"
                : "locked",
          }),
        );
      }
    }
    if (import.meta.env.MODE === "managed" && status === 401)
      window.dispatchEvent(new Event("sova:expired"));
    if (!ok)
      throw new ApiError(
        status,
        typeof data.detail === "string"
          ? data.detail
          : "Не удалось выполнить запрос",
      );
    return data;
  } finally {
    window.clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}
export const errorText = (e: unknown) =>
  e instanceof ApiError ? e.message : "Сервер недоступен. Попробуйте ещё раз.";
export const telegramLink = (link: string | null) =>
  link &&
  /^https:\/\/t\.me\/(?:c\/\d+|[a-zA-Z][\w]{3,31})\/(?:\d+\/)?\d+$/.test(link)
    ? link
    : null;
export const id = encodeURIComponent;
export const date = (iso: string, timeZone?: string, showZone = false) => {
  const moscow = showZone && timeZone === "Europe/Moscow";
  const formatted = new Date(iso).toLocaleString("ru-RU", {
    timeZone,
    timeZoneName: showZone && !moscow ? "short" : undefined,
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  return moscow ? formatted + " МСК" : formatted;
};
export const nameOf = (s: Source) => s.label || s.title;
export const count = (n: number) => n.toLocaleString("ru-RU");
export function toggle<T>(list: T[], item: T) {
  return list.includes(item) ? list.filter((x) => x !== item) : [...list, item];
}
