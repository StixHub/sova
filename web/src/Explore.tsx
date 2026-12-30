import { Conversation } from "./Conversation";
import { lazy, Suspense, memo, useRef, useState } from "react";
import "./answer.css";
import {
  SlidersHorizontal,
  Search as SearchIcon,
  CircleX,
  Clock3,
  ChevronRight,
  ExternalLink,
  ArrowUpRight,
  ChevronDown,
} from "lucide-react";
import {
  api,
  citationNumbers,
  id,
  nameOf,
  date,
  type Answer,
  type Folder,
  type Message,
  type Dialog,
} from "./api";
import { Avatar, useApp, useGet } from "./ui";
import { Reference, messageLink } from "./Reference";
function Citation({
  m,
  number,
  compact = false,
}: {
  m: Message;
  number?: number;
  compact?: boolean;
}) {
  const { go, state } = useApp();
  const linked = state.mode === "personal" && messageLink(m);
  return (
    <div className="reference">
      <Reference m={m} className="citation">
        <span className="byline">
          {number && <b>[{number}]</b>} <bdi>{m.author}</bdi>{" "}
          <small>{date(m.sent_at)}</small>
        </span>
        <small>{m.source_title}</small>
        {!compact && <span>{m.text}</span>}
        {linked && (
          <strong>
            В Telegram <ExternalLink size={13} />
          </strong>
        )}
      </Reference>
      {linked && (
        <button
          className="reference-context"
          onClick={() => go("Сообщение", { message: m })}
        >
          Контекст
        </button>
      )}
    </div>
  );
}
function ThreadSources({
  sources,
  references,
  searchText,
  compact,
}: {
  compact?: boolean;
  searchText?: string;
  sources: Message[];
  references: Set<number>;
}) {
  const { state, go } = useApp();
  const items = sources
    .map((m, i) => ({ m, n: i + 1 }))
    .filter(({ n }) => !references.size || references.has(n));
  if (!items.length) return null;
  const multiple = items.length > 1;
  const links = items.map(({ m, n }) => {
    const linked = state.mode === "personal" && messageLink(m);
    return (
      <div key={n} className="thread-source">
        <Reference m={m} className="citation">
          <span className="thread-source-label">
            <span className="thread-source-title">{m.source_title}</span>
            {searchText !== undefined &&
              m.text.trim() &&
              !searchText.includes(m.text.trim()) && (
                <span className="thread-excerpt">{m.text}</span>
              )}
          </span>
          <span className={multiple ? "thread-index" : "thread-sr"}>[{n}]</span>
          {linked ? (
            <ArrowUpRight size={14} />
          ) : (
            <ChevronRight size={13} strokeWidth={2.5} />
          )}
          <span className="thread-sr">
            {linked ? "Открыть в Telegram" : "Показать контекст"} · {m.author} ·{" "}
            {date(m.sent_at)}
          </span>
        </Reference>
        {linked && (
          <button
            className="thread-context"
            onClick={() => go("Сообщение", { message: m })}
          >
            Контекст
          </button>
        )}
      </div>
    );
  });
  if ((compact || items.length > 2) && searchText === undefined)
    return (
      <details className="thread-sources">
        <summary>
          Источники · {items.length}
          <ChevronDown size={16} />
        </summary>
        {links}
      </details>
    );
  return <div className="thread-sources">{links}</div>;
}

// Keep answers readable if an open tab outlives a deployed chunk.
const Markdown = lazy(() =>
  import("./AnswerMarkdown").catch(() => ({
    default: ({ text }: { text: string }) => (
      <div style={{ whiteSpace: "pre-wrap" }}>{text}</div>
    ),
  })),
);
const AnswerText = memo(function AnswerText(props: {
  text: string;
  sources: Message[];
}) {
  return (
    <Suspense
      fallback={
        <span role="status" className="markdown-loading">
          Загружаю ответ…
        </span>
      }
    >
      <Markdown {...props} />
    </Suspense>
  );
});

export function Result({
  answer,
  digest = false,
  chat = false,
}: {
  answer: Answer;
  digest?: boolean;
  chat?: boolean;
}) {
  // History stores archive editions without the generating model name.
  const rich =
    !!answer.engine ||
    answer.mode === "ai" ||
    (digest && answer.mode === "archive");
  const references = citationNumbers(answer);
  const text = (
    answer.mode === "demo" ? answer.text.replace(/^Демо · /, "") : answer.text
  ).replace(/\nИстория доступна не полностью\.$/, (m) =>
    answer.partial ? "" : m,
  );
  const demoLines =
    answer.mode === "demo"
      ? new Set(
          text
            .split("\n")
            .map((line) => line.replace(/\s*\[\d+\]$/, "").trim()),
        )
      : null;
  // Only fold a redundant trailing marker. A bracket in a quoted message is content.
  const body =
    chat && !answer.engine && references.size === 1
      ? text.replace(/\s+\[(\d+)\]\s*$/, (marker, n) => {
          const source = answer.sources[Number(n) - 1];
          return !source || text.trimEnd().endsWith(source.text.trim())
            ? marker
            : "";
        })
      : text;
  const parts = digest ? text.split("\n\n") : [body];
  const hasPeriod = parts.length > 1 && parts[0].includes(" · ");
  const content = rich ? (
    <>
      {hasPeriod && <small>{parts[0]}</small>}
      <AnswerText
        text={hasPeriod ? parts.slice(1).join("\n\n") : body}
        sources={answer.sources}
      />
    </>
  ) : (
    <>
      {parts.map((part, i) =>
        i === 0 && hasPeriod ? (
          <small key={i}>{part}</small>
        ) : (
          <div key={i}>
            {part.split(/(\[\d+\])/).map((token, j) => {
              const m = j % 2 && answer.sources[Number(token.slice(1, -1)) - 1];
              return m ? (
                <Reference key={j} m={m} className="reference-number">
                  {token}
                </Reference>
              ) : (
                token
              );
            })}
          </div>
        ),
      )}
    </>
  );
  const warning = answer.partial &&
    !text.includes("Данные неполные.") &&
    !text.includes("охватывает только часть истории") && (
      <p className="pending">
        История неполная. Часть сообщений ещё недоступна.
      </p>
    );
  return (
    <>
      {!digest && !chat && (
        <h2 className={answer.mode === "demo" ? "demo-answer" : undefined}>
          {
            {
              demo: "Ответ",
              ai: "Ответ модели",
              search: "Поиск по словам",
              archive: "Учебный архив",
            }[answer.mode]
          }
        </h2>
      )}
      {chat ? (
        <>
          <div className="bubble">
            {warning}
            {content}
          </div>
          <ThreadSources
            compact={!!answer.engine && references.size > 0}
            sources={answer.sources}
            references={references}
            searchText={
              answer.mode === "search" && !references.size ? text : undefined
            }
          />
        </>
      ) : (
        <>
          {warning}
          <div className={digest ? "bubble digest" : "bubble"}>{content}</div>
        </>
      )}
      {!chat && !!answer.sources.length && (
        <>
          <h2>{digest ? "Источники" : "Источники ответа"}</h2>
          <div className="group">
            {answer.sources.map(
              (m, i) =>
                (!references.size || references.has(i + 1)) && (
                  <Citation
                    key={i}
                    number={i + 1}
                    m={m}
                    compact={
                      !!demoLines &&
                      (demoLines.has(m.text.trim()) ||
                        text.includes("«" + m.text.trim() + "»"))
                    }
                  />
                ),
            )}
          </div>
        </>
      )}
    </>
  );
}
function EvidenceRow({
  message,
  selected = false,
}: {
  message: Message;
  selected?: boolean;
}) {
  return (
    <article
      className={selected ? "bubble evidence-focus" : "evidence-neighbor"}
    >
      <div className="evidence-meta">
        <bdi>{message.author}</bdi>
        <time dateTime={message.sent_at}>{date(message.sent_at)}</time>
      </div>
      <div className="evidence-body">{message.text}</div>
      <Reference m={message} className="evidence-link" context>
        <ArrowUpRight size={17} aria-hidden="true" />
        {selected ? "Открыть в Telegram" : "В Telegram"}
      </Reference>
    </article>
  );
}
export function Evidence({ message: m }: { message: Message }) {
  const [data, loading] = useGet<{ message: Message; context: Message[] }>(
    "/messages/" + id(m.source_id) + "/" + id(m.id),
  );
  if (!data) return loading;
  const nearby = data.context.filter((x) => x.id !== data.message.id);
  return (
    <div className="evidence">
      <div className="evidence-chat">
        <Avatar id={data.message.source_id} name={data.message.source_title} />
        <div>
          <h2>{data.message.source_title}</h2>
          <small>Сообщение № {data.message.id}</small>
        </div>
      </div>
      <EvidenceRow message={data.message} selected />
      <h2>Рядом в чате</h2>
      {nearby.length ? (
        <div className="group">
          {nearby.map((x) => (
            <EvidenceRow key={x.id} message={x} />
          ))}
        </div>
      ) : (
        <p>Других доступных сообщений рядом нет.</p>
      )}
    </div>
  );
}
export function Explore({
  ask,
  initialFolder,
}: {
  ask: boolean;
  initialFolder?: Folder;
}) {
  return ask ? (
    <Conversation Result={Result} initialFolder={initialFolder} />
  ) : (
    <Search />
  );
}
function Search() {
  const { state, run } = useApp();
  const [dialogs, loading] = useGet<Dialog[]>("/catalog");
  const [q, setQ] = useState("");
  const query = useRef<HTMLInputElement>(null);
  const [filters, show] = useState(false);
  const [source, setSource] = useState("");
  const [topic, setTopic] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [result, setResult] = useState<{
    messages: Message[];
    versions: Map<string, string>;
  }>();
  const request = useRef(0);
  function clearResults() {
    request.current++;
    setResult(undefined);
  }
  // Pin versions before fetch. A search across chats can still show hits
  // from unchanged sources even if a different chat lost a message.
  const versions = new Map(
    state.sources.map((s) => [
      s.id,
      JSON.stringify([s.selection_version, s.evidence_version]),
    ]),
  );
  const visible = result?.messages.filter(
    (m) =>
      versions.has(m.source_id) &&
      versions.get(m.source_id) === result.versions.get(m.source_id),
  );
  const changed = visible?.length !== result?.messages.length;
  const messages = changed && !visible?.length ? undefined : visible;
  const s = state.sources.find((x) => x.id === source);
  const topics = dialogs
    ?.find((x) => x.id === source)
    ?.topics.filter((t) => !s?.topic_ids.length || s.topic_ids.includes(t.id));
  function submit(question: string) {
    run(async () => {
      clearResults();
      const current = request.current;
      const params = new URLSearchParams({ q: question });
      for (const [k, v] of Object.entries({
        source_id: source,
        topic_id: topic,
        since,
        until,
      }))
        if (v) params.set(k, v);
      const messages = await api<Message[]>("/search?" + params);
      if (current === request.current) setResult({ messages, versions });
    });
  }
  const criteria = [
    s && nameOf(s),
    topics?.find((t) => t.id === topic)?.title,
    since && "с " + since,
    until && "по " + until,
  ]
    .filter(Boolean)
    .join(" · ");
  function clearFilters() {
    setSource("");
    setTopic("");
    setSince("");
    setUntil("");
    clearResults();
  }
  return (
    <div className="message-search">
      <form
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          submit(q.trim());
        }}
      >
        <div className="message-query">
          <div className="message-pill">
            <button type="submit" aria-label="Найти">
              <SearchIcon size={20} />
            </button>
            <input
              ref={query}
              value={q}
              aria-label="Запрос"
              enterKeyHint="search"
              placeholder="Поиск по сообщениям"
              onChange={(e) => {
                setQ(e.target.value);
                clearResults();
              }}
            />
            {q && (
              <button
                type="button"
                aria-label="Очистить запрос"
                onClick={() => {
                  setQ("");
                  clearResults();
                  query.current?.focus();
                }}
              >
                <CircleX size={18} />
              </button>
            )}
          </div>
          <button
            type="button"
            className="glass-circle"
            aria-label="Фильтры"
            aria-expanded={filters}
            onClick={() => show(!filters)}
          >
            <SlidersHorizontal size={20} />
          </button>
        </div>
        {!filters && criteria && (
          <button
            type="button"
            className="search-criteria"
            onClick={() => show(true)}
          >
            <span>{criteria}</span>
            <ChevronDown size={16} />
          </button>
        )}
        {filters && (
          <div className="group message-filters">
            <label>
              Источник
              <select
                value={source}
                onChange={(e) => {
                  setSource(e.target.value);
                  setTopic("");
                  clearResults();
                }}
              >
                <option value="">Все источники</option>
                {state.sources.map((x) => (
                  <option value={x.id} key={x.id}>
                    {nameOf(x)}
                  </option>
                ))}
              </select>
            </label>

            {source && !dialogs && loading}
            {!!topics?.length && (
              <label>
                Тема
                <select
                  value={topic}
                  onChange={(e) => {
                    clearResults();
                    setTopic(e.target.value);
                  }}
                >
                  <option value="">Все доступные</option>
                  {topics.map((t) => (
                    <option value={t.id} key={t.id}>
                      {t.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <div className="search-dates">
              {" "}
              <label>
                С даты (UTC)
                <input
                  type="date"
                  value={since}
                  max={until}
                  onChange={(e) => {
                    clearResults();
                    setSince(e.target.value);
                  }}
                />
              </label>
              <label>
                По дату (UTC)
                <input
                  type="date"
                  value={until}
                  min={since}
                  onChange={(e) => {
                    clearResults();
                    setUntil(e.target.value);
                  }}
                />
              </label>
            </div>
            {!!criteria && (
              <button type="button" className="link" onClick={clearFilters}>
                Сбросить фильтры
              </button>
            )}
          </div>
        )}
        {!messages && !q.trim() && (
          <button type="submit" className="recent-search">
            <Clock3 size={19} />
            <span>Показать последние сообщения</span>
            <ChevronRight size={16} />
          </button>
        )}
      </form>
      {changed && (
        <p role="status">
          Сообщения изменились. Повторите поиск, чтобы обновить результаты.
        </p>
      )}
      {messages &&
        (!messages.length ? (
          <div className="empty-search">
            <SearchIcon size={30} strokeWidth={1.6} />
            <h2>Ничего не найдено</h2>
            <p>
              {criteria
                ? "Попробуйте другой запрос или измените фильтры."
                : "Попробуйте другие слова."}
            </p>
          </div>
        ) : (
          <div className="group message-results">
            {messages.map((m) => (
              <Citation m={m} key={m.source_id + ":" + m.id} />
            ))}
          </div>
        ))}
    </div>
  );
}
