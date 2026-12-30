import { localReason } from "./HomeStatus";
import { useLayoutEffect, useRef, useState, type ComponentType } from "react";
import {
  ArrowUp,
  ChevronRight,
  History,
  ChevronLeft,
  ArrowUpRight,
  MessageCircle,
  Plus,
  Trash2,
} from "lucide-react";
import {
  api,
  appBrand,
  ApiError,
  date,
  errorText,
  id,
  nameOf,
  type Answer,
  type Folder,
  type Source,
} from "./api";
import { useApp, useGet } from "./ui";
import { Mark } from "./Ribbon";
import "./conversation.css";

// Both the article and bubble are positioned relative to the scrollable list.
function followLatest(list: HTMLElement, resizing = false) {
  if (!list.clientHeight) return; // Hidden behind message context.
  const turn = list.lastElementChild as HTMLElement | null;
  const reply = turn?.querySelector<HTMLElement>(".bubble");
  if (!turn || !reply) {
    list.scrollTop = list.scrollHeight;
    return;
  }
  // Prefer the whole exchange. For a tall question, keep its final lines
  // above the answer and reserve at least half the viewport for the reply.
  const height = list.clientHeight;
  const question = reply.offsetTop - turn.offsetTop;
  const target =
    question <= height - Math.min(96, height / 2)
      ? turn.offsetTop
      : reply.offsetTop - Math.min(60, height / 3);
  const bottom = Math.max(0, list.scrollHeight - height);
  list.scrollTop = Math.min(
    bottom,
    Math.max(resizing ? list.scrollTop : 0, target),
  );
}

type Summary = {
  id: string;
  title: string;
  updated_at: string;
  source_ids: string[];
  turn_count: number;
};
type Turn = {
  id: string;
  question: string;
  answer: Answer;
  created_at?: string;
};
type Thread = Summary & { turns: Turn[] };
type Question = {
  conversation_id: string | null;
  source_ids: string[];
  question: string;
  request_id: string;
  selection_versions?: Record<string, string>;
  parent_turn_id?: string;
};
type Reply = Answer & {
  conversation_id: string;
  turn_id: string;
  created_at?: string;
};
type Scope = {
  key: string;
  ids: string[];
  title: string;
  launchVersion?: string;
};
const all: Scope = { key: "", title: "Все чаты", ids: [] };
function folderScope(f: Folder): Scope {
  return { key: "folder:" + f.id, title: f.title, ids: [...f.source_ids] };
}
function matchScope(ids: string[], chats: Scope[], folders: Scope[]) {
  if (!ids.length) return all;
  if (ids.length === 1) return chats.find((c) => c.ids[0] === ids[0]);
  const matches = folders.filter((f) => sameMembers(ids, f.ids));
  return matches.length === 1 ? matches[0] : undefined;
}
function scopeTitle(ids: string[], chats: Scope[], folders: Scope[]) {
  const match = matchScope(ids, chats, folders);
  if (!match) return "Чатов: " + ids.length;
  if (!ids.length) return all.title;
  return (ids.length === 1 ? "Чат" : "Папка") + " «" + match.title + "»";
}

function invalidConversation(e: unknown) {
  return e instanceof ApiError && [401, 403, 404, 409, 410].includes(e.status);
}
// Preserve open conversations from existing installations.
const storageKey = "vetka.activeConversation";
function remembered() {
  try {
    return sessionStorage.getItem(storageKey);
  } catch {
    return null;
  }
}
function remember(value: string | null) {
  try {
    if (value) sessionStorage.setItem(storageKey, value);
    else sessionStorage.removeItem(storageKey);
  } catch {
    /* Storage can be disabled in an embedded webview. History still works. */
  }
}
function sameMembers(a: string[], b: string[]) {
  if (a.length !== b.length) return false;
  const ids = new Set(a);
  return b.every((x) => ids.delete(x));
}
const livePrompts = [
  "Что нового?",
  "Что обсуждают?",
  "Какие есть файлы?",
  "Что пишут про встречи?",
];
const studyPrompts = [
  "Что по учёбе?",
  "Что у меня завтра?",
  "Какие ближайшие сроки?",
  "Какие есть файлы?",
];
const examples: [string, string, string][] = [
  [
    "practice",
    "reports",
    "Как изменился срок сдачи отчёта по практике для П-21 и П-22?",
  ],
  ["practice", "documents", "Подойдёт электронная подпись?"],
  ["office", "", "До скольки приём в пятницу?"],
  ["library", "", "Когда работает библиотека по субботам?"],
  ["lab", "data", "Какие единицы измерения в третьем столбце?"],
  ["lab", "seminar", "Что разбираем в четверг?"],
  ["project", "demo", "Когда репетиция защиты?"],
  ["project", "design", "Какой вариант карты берём?"],
  ["course", "exam", "Сколько задач нужно для допуска к зачёту?"],
  ["course", "work", "Что можно использовать в шестой задаче?"],
  ["studio-orders", "", "Какой тираж согласовал клиент?"],
  ["studio-team", "", "Когда встреча с заказчиком?"],
  ["studio-budget", "", "Какой лимит на рекламу?"],
];
function suggestion(sources: Source[]) {
  return examples.find(([id, topic]) =>
    sources.some(
      (s) =>
        s.id === id &&
        s.model_allowed &&
        ["ready", "indexing", "reviewing"].includes(s.status) &&
        s.indexed > 0 &&
        (!s.topic_ids.length || s.topic_ids.includes(topic)),
    ),
  );
}

function SessionTime({ value }: { value?: string }) {
  if (!value) return null;
  const stamp = new Date(value);
  if (!Number.isFinite(stamp.getTime())) return null;
  const today = stamp.toDateString() === new Date().toDateString();
  return (
    <time dateTime={value}>
      {today
        ? "Сегодня, " +
          stamp.toLocaleTimeString("ru-RU", {
            hour: "2-digit",
            minute: "2-digit",
          })
        : date(value)}
    </time>
  );
}

function Archive({
  chats,
  folders,
  open,
  removed,
  saving,
  setSaving,
}: {
  chats: Scope[];
  folders: Scope[];
  open: (key: string) => void;
  removed: (key?: string) => void;
  saving: boolean;
  setSaving: (v: boolean) => void;
}) {
  const [list, loading] = useGet<Summary[]>("/conversations");

  const [error, setError] = useState("");
  async function erase(item?: Summary) {
    if (
      !window.confirm(
        item
          ? "Удалить диалог «" + item.title + "»?"
          : "Удалить все диалоги в приложении? История в боте сохранится.",
      )
    )
      return;
    setSaving(true);
    try {
      await api(
        item
          ? "/conversations/" + id(item.id) + "/delete"
          : "/conversations/clear",
        {},
      );
      removed(item?.id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="thread-archive">
      {error && <p role="alert">{error}</p>}
      {!list ? (
        loading
      ) : !list.length ? (
        <p>Нет доступных диалогов</p>
      ) : (
        <div className="group">
          {list.map((item) => (
            <div key={item.id} className="thread-record">
              <button
                disabled={saving}
                className="grow"
                onClick={() => open(item.id)}
              >
                <span className="thread-record-icon">
                  <MessageCircle size={21} strokeWidth={1.7} />
                </span>
                <span className="thread-record-text">
                  <span>{item.title}</span>
                  <small>{scopeTitle(item.source_ids, chats, folders)}</small>
                  <small>
                    {date(item.updated_at)} · Вопросов: {item.turn_count}
                  </small>
                </span>
              </button>
              <button
                disabled={saving}
                aria-label={"Удалить диалог «" + item.title + "»"}
                onClick={() => erase(item)}
              >
                <Trash2 size={19} />
              </button>
            </div>
          ))}
        </div>
      )}
      <p>
        На сервере остаются 30 последних диалогов, до 50 вопросов в каждом.
        Храним до 30 дней с первого ответа или меньше по вашим настройкам. Чат с
        ботом ведётся отдельно.
      </p>
      {list && (
        <button
          className="thread-clear"
          disabled={saving}
          onClick={() => erase()}
        >
          Очистить историю
        </button>
      )}
    </div>
  );
}

type ConversationProps = {
  Result: ComponentType<{ answer: Answer; chat?: boolean }>;
  initialFolder?: Folder;
};
export function Conversation(props: ConversationProps) {
  const folder = props.initialFolder;
  // Evidence overlays retain the same route. A different launch must start from scratch.
  return (
    <Dialog
      key={
        folder
          ? JSON.stringify([folder.id, folder.version, folder.source_ids])
          : "overview"
      }
      {...props}
    />
  );
}
function Dialog({ Result, initialFolder }: ConversationProps) {
  const { state, back, validateEvidence } = useApp();
  const folders = (state.folders ?? []).map(folderScope);
  const initialScope = initialFolder
    ? { ...folderScope(initialFolder), launchVersion: initialFolder.version }
    : all;
  const chats: Scope[] = state.sources.map((s) => ({
    key: "source:" + s.id,
    title: nameOf(s),
    ids: [s.id],
  }));
  const options = [all, ...folders, ...chats];
  // Keep the submitted snapshot if a folder changes during a conversation.
  const [scope, setScope] = useState<Scope>(initialScope);
  const scopeFilter = new Set(scope.ids);
  const promptSources = state.sources.filter(
    (s) => !scopeFilter.size || scopeFilter.has(s.id),
  );
  const starts = promptSources.some((s) => s.live)
    ? promptSources.every((s) => s.live)
      ? livePrompts
      : ["Что нового?", "Что по учёбе?", "Что обсуждают?", "Какие есть файлы?"]
    : studyPrompts;
  const [active, setActive] = useState(() =>
    initialFolder ? null : remembered(),
  );
  const [loading, setLoading] = useState(!!active);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [{ draft, held }, setInput] = useState({ draft: "", held: "" });
  function setDraft(draft: string) {
    setInput((previous) => ({ ...previous, draft }));
  }
  const [pending, setPending] = useState<Question>();
  const [stream, setStream] = useState("");
  const draftScope = JSON.stringify(
    state.sources
      .filter((s) => !scope.ids.length || scope.ids.includes(s.id))
      .map((s) => [s.id, s.selection_version, s.evidence_version]),
  );
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [notice, setNotice] = useState("");
  const [checking, setChecking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [archive, setArchive] = useState(false);
  const [revision, refresh] = useState(0);
  const detail = useRef<AbortController | null>(null);
  // A newer revision may supersede a detail read after POST has committed.
  // Keep the acknowledgement across reads until we see canonical history.
  const deliveredTurn = useRef<string | null>(null);
  const epoch = useRef(0);
  const request = useRef<AbortController | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const pinned = useRef(true);
  function validLaunch(s: Scope) {
    return (
      s.launchVersion === undefined ||
      state.folders?.some(
        (f) =>
          "folder:" + f.id === s.key &&
          f.version === s.launchVersion &&
          sameMembers(f.source_ids, s.ids),
      )
    );
  }
  const selected =
    validLaunch(scope) &&
    options.find((o) => o.key === scope.key && sameMembers(o.ids, scope.ids));
  const available = new Map(
    state.sources.map((s) => [s.id, s.selection_version]),
  );
  const valid = (s: Scope) =>
    !s.key ||
    (s.ids.length > 0 &&
      validLaunch(s) &&
      s.ids.every((x) => !!available.get(x)));

  const readable = !loading && !readError && valid(scope);
  useLayoutEffect(() => {
    validateEvidence?.(readable ? turns : []);
  }, [validateEvidence, readable, turns]);

  function closeArchive() {
    if (saving) return;
    pinned.current = true;
    setArchive(false);
  }
  useLayoutEffect(() => {
    if (!archive) return;
    function back(event: Event) {
      event.preventDefault();
      closeArchive();
    }
    window.addEventListener("sova:dialog-back", back);
    return () => window.removeEventListener("sova:dialog-back", back);
  }, [archive, saving]);

  function cancelRead() {
    deliveredTurn.current = null;
    detail.current?.abort();
    detail.current = null;
    setChecking(false);
  }

  function reset(next: Scope, keepDraft = false) {
    cancelRead();
    setNotice("");
    setReadError("");
    pinned.current = true;
    request.current?.abort();
    request.current = null;
    remember(null);
    setActive(null);
    setTurns([]);
    setError("");
    setLoading(false);
    if (!keepDraft) setInput({ draft: "", held: "" });
    setPending(undefined);
    setStream("");
    setScope(next);
    setArchive(false);
  }
  function startNew() {
    const prompt =
      draft.trim() || held || pending
        ? "Начать новый диалог? Текущий ввод не сохранится."
        : "Начать новый диалог? Этот диалог останется в истории.";
    if (
      (turns.length || pending || draft.trim() || held) &&
      !window.confirm(prompt)
    )
      return;
    reset(scope);
  }
  function resume(key: string) {
    reset(initialScope);
    remember(key);
    setActive(key);
    setLoading(true);
    void readThread(key, { opening: true });
  }

  function restoreQuestion(question: string) {
    setInput((current) =>
      current.draft && current.draft !== question
        ? { ...current, held: question }
        : { ...current, draft: question },
    );
    setPending(undefined);
    setError("");
  }

  // A state poll can race both a submitted turn and another window's deletion.
  // Detail reads replace one another, but must not cancel an unrelated write.
  async function readThread(
    key: string,
    { opening = false, failed }: { opening?: boolean; failed?: Question } = {},
  ) {
    const delivered = deliveredTurn.current;
    detail.current?.abort();
    const task = new AbortController();
    detail.current = task;
    setChecking(true);
    try {
      const thread = await api<Thread>(
        "/conversations/" + id(key),
        undefined,
        task.signal,
      );
      if (task.signal.aborted) return;
      if (opening) {
        const choice = matchScope(thread.source_ids, chats, folders);
        setScope(
          choice ?? {
            key: "saved",
            title: "Выбранные чаты · " + thread.source_ids.length,
            ids: thread.source_ids,
          },
        );
      }
      const changed = !opening && thread.turns.at(-1)?.id !== turns.at(-1)?.id;
      // The write response identifies our turn. Reconcile again on completion
      // rather than showing the same question as both pending and committed.
      if (changed && request.current) return;
      if (changed && thread.turns.at(-1)?.id !== delivered) {
        const retry = delivered ? undefined : (failed ?? pending);
        if (retry) {
          setPending(undefined);
          setError("");
          if (
            !thread.turns
              .slice(turns.length)
              .some((t) => t.question === retry.question)
          )
            restoreQuestion(retry.question);
        }
        setNotice(
          "Диалог изменился. Проверьте последние ответы перед отправкой.",
        );
      }
      deliveredTurn.current = null;
      setTurns(thread.turns);
      setReadError("");
      setLoading(false);
    } catch (e) {
      if (task.signal.aborted) return;
      if (invalidConversation(e)) {
        deliveredTurn.current = null;
        setTurns([]);
        setReadError("");
        request.current?.abort();
        request.current = null;
        if (!opening && pending && !delivered)
          restoreQuestion(pending.question);
        remember(null);
        setActive(null);
        if (!opening) {
          setLoading(false);
          setNotice(
            "Диалог удалён или недоступен. Проверьте область перед началом нового диалога.",
          );
          return;
        }
      }
      setReadError(errorText(e));
    } finally {
      if (!task.signal.aborted) {
        // Only the winning read replaces the pending pair (or shows its error).
        if (delivered) setPending(undefined);
        detail.current = null;
        setChecking(false);
      }
    }
  }

  useLayoutEffect(() => {
    if (active) resume(active);
    return () => {
      request.current?.abort();
      detail.current?.abort();
    };
  }, []);
  const version = state.conversations_version;
  const previousVersion = useRef(version);
  useLayoutEffect(() => {
    setStream("");
  }, [draftScope, version]);
  useLayoutEffect(() => {
    if (previousVersion.current === version) return;
    previousVersion.current = version;
    epoch.current++;
    if (active) void readThread(active, { opening: loading });
  }, [version]);
  useLayoutEffect(() => {
    const viewport = window.visualViewport;
    const thread = root.current;
    const main = thread?.closest("main");
    if (!viewport || !main || !thread) return;
    const resize = () => {
      thread.classList.toggle("compact-chat", viewport.height < 550);
      main.style.setProperty("--chat-height", viewport.height + "px");
      main.style.setProperty("--chat-offset", viewport.offsetTop + "px");
      const el = list.current;
      if (el && pinned.current) followLatest(el, true);
    };
    resize();
    viewport.addEventListener("resize", resize);
    viewport.addEventListener("scroll", resize);
    return () => {
      viewport.removeEventListener("resize", resize);
      viewport.removeEventListener("scroll", resize);
      thread.classList.remove("compact-chat");
      main.style.removeProperty("--chat-height");
      main.style.removeProperty("--chat-offset");
    };
  }, []);
  useLayoutEffect(() => {
    const el = field.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
    if (list.current && pinned.current) followLatest(list.current, true);
  }, [draft, archive, loading, readError]);
  useLayoutEffect(() => {
    const el = list.current;
    if (!el) return;
    if (pinned.current) followLatest(el);
    // WebKit can adjust scrollTop as earlier replies grow. Reposition
    // once, before that adjustment fires a scroll event, on a cold load.
    if (!el.querySelector(".markdown-loading")) return;
    const observer = new MutationObserver(() => {
      if (el.querySelector(".markdown-loading")) return;
      observer.disconnect();
      if (pinned.current) followLatest(el);
    });
    observer.observe(el, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [turns.at(-1)?.id, pending, error, archive, stream]);
  async function send(payload: Question) {
    if (request.current || detail.current) return;
    const task = new AbortController();
    const started = epoch.current;
    request.current = task;
    setNotice("");
    setStream("");
    setPending(payload);
    setError("");
    pinned.current = true;
    try {
      const answer = await api<Reply>(
        "/ask",
        payload,
        task.signal,
        state.study_writer &&
          (!state.home_setup || state.home_setup.model?.questions)
          ? (text) => {
              if (
                request.current === task &&
                !task.signal.aborted &&
                started === epoch.current
              )
                setStream(text);
            }
          : undefined,
      );
      if (task.signal.aborted) return;
      request.current = null;
      setStream("");
      refresh((value) => value + 1);
      setActive(answer.conversation_id);
      remember(answer.conversation_id);
      if (started !== epoch.current) {
        // A late POST must not bring back a deleted or superseded answer.
        deliveredTurn.current = answer.turn_id;
        void readThread(answer.conversation_id);
      } else {
        setPending(undefined);
        setTurns((old) => [
          ...old,
          {
            id: answer.turn_id,
            question: payload.question,
            answer,
            created_at: answer.created_at,
          },
        ]);
      }
    } catch (e) {
      if (task.signal.aborted) return;
      request.current = null;
      setStream("");
      if (e instanceof ApiError && e.status === 409) {
        restoreQuestion(payload.question);
        setNotice("Проверьте диалог и выберите чаты заново перед отправкой.");
        if (payload.conversation_id) void readThread(payload.conversation_id);
      } else if (invalidConversation(e)) {
        cancelRead();
        setReadError("");
        restoreQuestion(payload.question);
        setTurns([]);
        remember(null);
        setActive(null);
        setNotice(errorText(e) + " Проверьте выбранные чаты.");
      } else {
        setError(errorText(e));
        if (started !== epoch.current && payload.conversation_id)
          void readThread(payload.conversation_id, { failed: payload });
      }
    }
  }
  function submit(question: string, choice = scope) {
    if (
      !question ||
      !valid(choice) ||
      request.current ||
      detail.current ||
      (pending && !error)
    )
      return;
    const parent = turns.at(-1);
    if (active && !parent) return;
    setScope(choice);
    setDraft("");
    void send({
      question,
      source_ids: choice.ids,
      ...(choice.ids.length
        ? {
            selection_versions: Object.fromEntries(
              choice.ids.map((key) => [key, available.get(key)!]),
            ),
          }
        : {}),
      conversation_id: active,
      ...(active && parent ? { parent_turn_id: parent.id } : {}),
      request_id: crypto.randomUUID(),
    });
  }
  const example =
    state.mode === "demo" &&
    !turns.length &&
    !active &&
    !notice &&
    !pending &&
    suggestion(
      state.sources.filter((s) => !scope.key || scope.ids.includes(s.id)),
    );
  const full = turns.length >= 50;
  const scopeTitle = selected
    ? selected.title
    : valid(scope)
      ? "Чатов: " + scope.ids.length
      : scope.title;
  const newDialog = (
    <button
      type="button"
      className="thread-new"
      aria-label="Новый диалог"
      title="Новый диалог"
      disabled={saving || !valid(scope)}
      onClick={startNew}
    >
      <Plus size={25} strokeWidth={2.2} />
    </button>
  );
  const swipeStart = useRef<{ x: number; y: number } | null>(null);
  return (
    <div
      ref={root}
      className="thread"
      onKeyDownCapture={(e) => {
        if (e.key === "Tab") e.currentTarget.dataset.keyboard = "true";
      }}
      onPointerDownCapture={(e) => {
        delete e.currentTarget.dataset.keyboard;
      }}
      onTouchStart={(e) => {
        const point = e.touches[0];
        swipeStart.current =
          archive && e.touches.length === 1 && point.clientX < 50
            ? { x: point.clientX, y: point.clientY }
            : null;
      }}
      onTouchEnd={(e) => {
        const point = e.changedTouches[0],
          start = swipeStart.current;
        swipeStart.current = null;
        if (
          archive &&
          start &&
          point.clientX - start.x > 80 &&
          Math.abs(point.clientY - start.y) < 42
        )
          closeArchive();
      }}
    >
      <div
        className={
          archive ? "thread-toolbar archive-toolbar" : "thread-toolbar"
        }
      >
        <button
          className="thread-back"
          aria-label="Назад"
          disabled={archive && saving}
          onClick={archive ? closeArchive : back}
        >
          <ChevronLeft size={26} strokeWidth={2.2} />
        </button>
        {archive ? (
          <button
            className="thread-title"
            aria-label="К диалогу"
            disabled={saving}
            onClick={closeArchive}
          >
            <strong>История диалогов</strong>
          </button>
        ) : (
          <div className="thread-title thread-picker">
            <Mark />
            <strong>
              <bdi>{loading ? "Загрузка…" : scopeTitle}</bdi>
              <ChevronRight size={14} strokeWidth={3} />
            </strong>
            <select
              aria-label="Область поиска"
              disabled={loading}
              value={selected ? scope.key : "saved"}
              onChange={(e) => {
                const choice = options.find((o) => o.key === e.target.value);
                if (choice && valid(choice)) reset(choice, true);
              }}
            >
              <option value="">Все чаты</option>
              {!selected && (
                <option value="saved">
                  {valid(scope) ? "Выбранные чаты" : "Папка недоступна"} ·{" "}
                  {scope.ids.length}
                </option>
              )}
              {!!folders.length && (
                <optgroup label="Папки">
                  {folders.map((o) => (
                    <option key={o.key} value={o.key} disabled={!valid(o)}>
                      {o.title} · {o.ids.length}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="Чаты">
                {chats.map((o) => (
                  <option key={o.key} value={o.key}>
                    {o.title}
                  </option>
                ))}
              </optgroup>
            </select>
          </div>
        )}
        {archive ? (
          newDialog
        ) : (
          <button
            className="thread-history"
            aria-label="История"
            title="История"
            onClick={() => setArchive(true)}
          >
            <History size={22} strokeWidth={1.9} />
          </button>
        )}
      </div>
      {archive ? (
        <Archive
          key={revision + ":" + version}
          chats={chats}
          folders={folders}
          saving={saving}
          setSaving={setSaving}
          open={resume}
          removed={(key) => {
            if (!root.current) return;
            if (!key || key === active) reset(initialScope);
            if (key) {
              refresh((v) => v + 1);
              setArchive(true);
            }
          }}
        />
      ) : !readable ? (
        <div className="thread-empty">
          {readError || !valid(scope) ? (
            <>
              <p role="alert">
                {readError ||
                  (scope.launchVersion !== undefined
                    ? "Папка пуста, изменилась или недоступна. Выберите область заново."
                    : "Часть чатов недоступна. Выберите другую область.")}
              </p>
              {active && readError ? (
                <button
                  className="link"
                  disabled={checking}
                  onClick={() => void readThread(active, { opening: loading })}
                >
                  Обновить диалог
                </button>
              ) : (
                <button className="link" onClick={() => reset(all)}>
                  Начать во всех чатах
                </button>
              )}
            </>
          ) : (
            <p role="status">Загружаю диалог…</p>
          )}
          {valid(scope) && newDialog}
        </div>
      ) : (
        <>
          <div
            className="thread-list"
            ref={list}
            role="log"
            aria-label="Переписка"
            onScroll={(e) => {
              const el = e.currentTarget;
              pinned.current =
                el.scrollHeight - el.clientHeight - el.scrollTop < 2;
            }}
          >
            <div className="thread-session">
              <span>
                {appBrand()}
                {state.mode === "demo" ? " · Демо" : ""}
              </span>
              <SessionTime value={turns[0]?.created_at} />
            </div>
            {!turns.length && !pending && !notice && !active && (
              <div className="thread-empty">
                <h2>Что найти в чатах?</h2>
                {localReason(state) && <p>{localReason(state)}</p>}
                {state.study_archive ? (
                  <div className="study-prompts">
                    {starts.map((question) => (
                      <button
                        key={question}
                        className="suggest"
                        onClick={() => submit(question, scope)}
                      >
                        <span>{question}</span>
                        <ArrowUpRight aria-hidden size={18} />
                      </button>
                    ))}
                  </div>
                ) : (
                  !example && <p>Задайте вопрос о переписке</p>
                )}
                {example && (
                  <>
                    <button
                      className="suggest"
                      onClick={() =>
                        submit(
                          example[2],
                          scope.key
                            ? scope
                            : chats.find((s) => s.ids[0] === example[0]),
                        )
                      }
                    >
                      <span>{example[2]}</span>
                      <ArrowUpRight size={19} />
                    </button>
                  </>
                )}
              </div>
            )}
            {turns.map((turn) => (
              <article key={turn.id}>
                <div className="outgoing">{turn.question}</div>
                <Result answer={turn.answer} chat />
              </article>
            ))}
            {pending && (
              <article>
                <div className="outgoing">{pending.question}</div>
                {error ? (
                  <div className="thread-error">
                    <span role="alert">{error}</span>
                    <button disabled={checking} onClick={() => send(pending)}>
                      Повторить
                    </button>
                  </div>
                ) : stream ? (
                  <div className="thread-stream" aria-busy="true">
                    <Result
                      chat
                      answer={{
                        mode: "ai",
                        text: stream,
                        partial: false,
                        sources: [],
                      }}
                    />
                  </div>
                ) : (
                  <div className="thread-pending" role="status">
                    <i />
                    <i />
                    <i />
                    <span className="thread-sr">Готовлю ответ</span>
                  </div>
                )}
              </article>
            )}
          </div>
          {notice && (
            <p className="thread-notice" role="alert">
              {notice}
            </p>
          )}
          {held && (
            <button
              className="link"
              onClick={() => setInput({ draft: held, held: draft })}
            >
              Другой черновик
            </button>
          )}
          {full ? (
            <button className="link" onClick={startNew}>
              Уже 50 вопросов · Новый диалог
            </button>
          ) : (
            <form
              className="thread-compose"
              onSubmit={(e) => {
                e.preventDefault();
                submit(draft.trim());
              }}
            >
              {newDialog}
              <div className="thread-field">
                <textarea
                  aria-label="Вопрос"
                  rows={1}
                  maxLength={4000}
                  ref={field}
                  placeholder="Сообщение"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (
                      e.key === "Enter" &&
                      !e.shiftKey &&
                      !e.nativeEvent.isComposing
                    ) {
                      e.preventDefault();
                      submit(draft.trim());
                    }
                  }}
                />
                <button
                  className="send"
                  disabled={checking || !draft.trim() || (!!pending && !error)}
                  aria-label="Спросить"
                >
                  <ArrowUp size={21} strokeWidth={2.9} />
                </button>
              </div>
            </form>
          )}
        </>
      )}
    </div>
  );
}
