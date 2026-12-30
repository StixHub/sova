import { useAvatar, type AvatarQueue } from "./avatars";
import {
  createContext,
  useId,
  useRef,
  useContext,
  useState,
  useEffect,
  type ReactNode,
} from "react";
import {
  ChevronRight,
  Search,
  X,
  Check,
  LoaderCircle,
  type LucideIcon,
} from "lucide-react";
import {
  api,
  errorText,
  type Answer,
  type Folder,
  type Message,
  type Dialog,
  type State,
} from "./api";
export type Tab = "Обзор" | "Источники" | "Поиск" | "Дайджесты" | "Настройки";
export type Page =
  | Tab
  | "Папка"
  | "Выбор чата"
  | "Настройка источника"
  | "Синхронизация"
  | "Вопрос"
  | "Сообщение"
  | "Расписание"
  | "Сводка"
  | "Выпуски"
  | "Доступ MCP"
  | "Приватность";
export type Route = {
  page: Page;
  key?: string;
  selectionVersion?: string;
  folder?: Folder;
  dialog?: Dialog;
  message?: Message;
};
type Context = {
  avatars?: AvatarQueue;
  state: State;
  back?: () => void;
  validateEvidence?: (items: { id: string; answer: Answer }[]) => void;
  go: (page: Page, data?: Omit<Route, "page">) => void;
  save: (
    path: string,
    data: object,
    destination?: Page,
    confirmText?: string,
  ) => void;
  busy: boolean;
  run: (fn: () => Promise<void>) => void;
  dirty: () => void;
};
export const Session = createContext<Context>(null!);
export const useApp = () => useContext(Session);
export function useGet<T>(path: string, revision?: string) {
  const [retry, setRetry] = useState(0);
  const [result, set] = useState<{ path: string; value?: T; error?: string }>({
    path,
  });
  useEffect(() => {
    const controller = new AbortController();
    set({ path });
    api<T>(path, undefined, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) set({ path, value });
      })
      .catch((e) => {
        if (!controller.signal.aborted) set({ path, error: errorText(e) });
      });
    return () => controller.abort();
  }, [path, retry, revision]);
  const current = result.path === path ? result : undefined;
  return [
    current?.value,
    current?.error ? (
      <button className="notice" onClick={() => setRetry(retry + 1)}>
        {current.error} Повторить
      </button>
    ) : (
      <LoaderCircle className="spin" aria-label="Загрузка" />
    ),
  ] as const;
}
export function Row({
  icon: Icon,
  color,
  leading,
  title,
  sub,
  action,
  end,
}: {
  icon?: LucideIcon;
  color?: string;
  leading?: ReactNode;
  title: ReactNode;
  sub?: ReactNode;
  action?: () => void;
  end?: ReactNode;
}) {
  const content = (
    <>
      {Icon && (
        <span className="tile" style={{ background: color }}>
          <Icon size={19} />
        </span>
      )}
      {leading}
      <span className="grow">
        <span>{title}</span>
        {sub && <small>{sub}</small>}
      </span>
      {end ?? (action && <ChevronRight size={17} className="muted" />)}
    </>
  );
  return action ? (
    <button className="row" onClick={action}>
      {content}
    </button>
  ) : (
    <div className="row">{content}</div>
  );
}
export function Choice({
  title,
  description,
  checked,
  onChange,
  disabled = false,
}: {
  title: string;
  description?: string;
  checked: boolean;
  onChange: () => void;
  disabled?: boolean;
}) {
  const hint = useId();
  return (
    <button
      type="button"
      className="row"
      role="checkbox"
      aria-label={title}
      aria-describedby={description ? hint : undefined}
      aria-checked={checked}
      disabled={disabled}
      onClick={onChange}
    >
      <span className="tick">
        {checked && <Check size={16} strokeWidth={3} />}
      </span>
      <span>
        <span>{title}</span>
        {description && <small id={hint}>{description}</small>}
      </span>
    </button>
  );
}
export function Switch({
  title,
  checked,
  onChange,
  disabled = false,
}: {
  title: string;
  checked: boolean;
  onChange: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      className="row"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={onChange}
    >
      <span className="grow">{title}</span>
      <span className="switch" aria-hidden="true" />
    </button>
  );
}
export function SearchField({
  label,
  placeholder,
  value,
  onChange,
  disabled = false,
}: {
  label: string;
  placeholder?: string;
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const field = useRef<HTMLInputElement>(null);
  return (
    <div className="search-field">
      <Search size={19} aria-hidden />
      <input
        type="search"
        ref={field}
        aria-label={label}
        placeholder={placeholder ?? label}
        value={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value)}
      />
      {value && (
        <button
          type="button"
          aria-label="Очистить поиск"
          disabled={disabled}
          onClick={() => {
            onChange("");
            field.current?.focus();
          }}
        >
          <X size={17} strokeWidth={2.6} />
        </button>
      )}
    </div>
  );
}

const gradients = [
  ["#65caff", "#1972f2"],
  ["#ffbd70", "#f26b4a"],
  ["#51d9bc", "#0a9d8d"],
  ["#ab9bff", "#7860dd"],
  ["#4bd4eb", "#0288c9"],
  ["#ff97ac", "#e04f80"],
  ["#8bafff", "#4e64dd"],
];
export function Avatar({ name, id }: { name: string; id: string }) {
  const { ref, src, forget } = useAvatar(useApp()?.avatars, id);
  const initials = (name.match(/[\p{L}\p{N}]+/gu) ?? [])
    .slice(0, 2)
    .map((s) => Array.from(s)[0])
    .join("")
    .toUpperCase();
  const hash = Array.from(name).reduce(
    (n, c) => (n * 31 + c.charCodeAt(0)) >>> 0,
    0,
  );
  const [top, bottom] = gradients[hash % gradients.length];
  return (
    <span
      aria-hidden
      className="avatar"
      ref={ref}
      style={{
        background: "linear-gradient(155deg," + top + "," + bottom + ")",
      }}
    >
      {initials || "#"}
      {src && (
        <img
          src={src}
          alt=""
          decoding="async"
          draggable={false}
          onError={forget}
        />
      )}
    </span>
  );
}
