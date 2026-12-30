import type { ReactNode } from "react";
import type { Message } from "./api";
import { useApp } from "./ui";

export function messageLink(m: Message) {
  if (typeof m.link !== "string") return null;
  // Match assistant/links.py, including legacy links without a topic.
  const match =
    /^https:\/\/t\.me\/(?:c\/[1-9][0-9]{0,19}(?:\/([1-9][0-9]{0,19}))?|[a-zA-Z0-9_]{1,32})\/([1-9][0-9]{0,19})$/.exec(
      m.link,
    );
  if (!match || match[2] !== m.id) return null;
  if (match[1] !== undefined && match[1] !== m.topic_id) return null;
  return m.link;
}

export function Reference({
  m,
  children,
  className,
  context = false,
}: {
  m: Message;
  children: ReactNode;
  className: string;
  context?: boolean;
}) {
  const { go, state } = useApp();
  const link = state.mode === "personal" && messageLink(m);
  const show = () => go("Сообщение", { message: m });
  if (!link && className === "reference-phrase") {
    // Buttons are atomic inline boxes in WebKit. A phrase must break
    // naturally inside the line, even when it opens local context.
    return (
      <span
        className={className}
        role="button"
        tabIndex={0}
        onClick={show}
        onKeyDown={(event) => {
          if (event.key === " " || event.key === "Enter") {
            event.preventDefault();
            show();
          }
        }}
      >
        {children}
      </span>
    );
  }
  if (!link)
    return context ? null : (
      <button className={className} onClick={show}>
        {children}
      </button>
    );
  return (
    <a
      className={className}
      href={link}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => {
        const web = (
          window as Window & {
            Telegram?: {
              WebApp?: { openTelegramLink?: (url: string) => void };
            };
          }
        ).Telegram?.WebApp;
        if (web?.openTelegramLink) {
          try {
            web.openTelegramLink(link);
            e.preventDefault();
          } catch {
            /* Older clients may expose the method but require the HTTPS link. */
          }
        }
      }}
    >
      {children}
    </a>
  );
}
