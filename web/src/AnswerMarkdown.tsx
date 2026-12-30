import { isValidElement, useRef, useState, type ReactNode } from "react";
import { Copy, Check } from "lucide-react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkBreaks from "remark-breaks";
import type { Message } from "./api";
import { Reference } from "./Reference";

function CodeBlock({ children }: { children?: ReactNode }) {
  const block = useRef<HTMLPreElement>(null);
  const [status, setStatus] = useState("");
  const type = isValidElement<{ className?: string }>(children)
    ? children.props.className
    : "";
  const language = /^language-([a-z0-9_+#.-]{1,24})$/i.exec(type ?? "")?.[1];
  async function copy() {
    const pre = block.current;
    if (!pre) return;
    try {
      await navigator.clipboard.writeText(
        (pre.textContent ?? "").replace(/\n$/, ""),
      );
      setStatus("Скопировано");
    } catch {
      if (!pre.isConnected) return;
      const range = document.createRange();
      range.selectNodeContents(pre);
      const selection = window.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      setStatus("Скопируйте вручную");
    }
  }
  return (
    <div className="answer-code">
      <div>
        <span>{language ?? "Код"}</span>
        <button
          type="button"
          onClick={copy}
          onBlur={() => setStatus("")}
          aria-label="Скопировать код"
        >
          {status === "Скопировано" ? <Check size={14} /> : <Copy size={14} />}
          <span aria-live="polite">{status || "Копировать"}</span>
        </button>
      </div>
      <pre ref={block} tabIndex={0}>
        {children}
      </pre>
    </div>
  );
}

// Use reference-style Markdown so the exact Telegram destination always
// comes from the authenticated source, never the model's text. The parser
// leaves code spans, fences and escaped brackets alone.
export default function AnswerMarkdown({
  text,
  sources,
}: {
  text: string;
  sources: Message[];
}) {
  const definitions = sources
    .map((_, i) => "[" + (i + 1) + "]: /source/" + (i + 1))
    .join("\n");
  return (
    <div className="answer-text">
      <Markdown
        remarkPlugins={[remarkGfm, remarkBreaks]}
        skipHtml
        components={{
          a: ({ href, children }) => {
            const number = Number(
              /^\/source\/([1-9]\d*)$/.exec(href ?? "")?.[1],
            );
            const source = sources[number - 1];
            if (!source) return <>{children}</>;
            const numbered = String(number) === children;
            return (
              <Reference
                m={source}
                className={numbered ? "reference-number" : "reference-phrase"}
              >
                {numbered ? "[" + number + "]" : children}
              </Reference>
            );
          },
          img: ({ alt }) => <>{alt}</>,
          table: ({ children }) => (
            <div
              className="answer-table"
              tabIndex={0}
              role="region"
              aria-label="Таблица"
            >
              <table>{children}</table>
            </div>
          ),
          pre: CodeBlock,
        }}
      >
        {text + "\n\n" + definitions}
      </Markdown>
    </div>
  );
}
