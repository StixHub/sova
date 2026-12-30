import { useState, useRef, useLayoutEffect } from "react";
import { FolderPlus, Pencil, Trash2, PlusCircle } from "lucide-react";
import { id, nameOf, toggle, scope, type Source, type Folder } from "./api";
import { Choice, SearchField, useApp } from "./ui";

export function FolderStrip({
  active,
  limit,
  choose,
}: {
  active?: string;
  limit?: number;
  choose: (folder?: Folder) => void;
}) {
  const { state } = useApp();
  const strip = useRef<HTMLDivElement>(null);
  const layout = JSON.stringify(
    (state.folders ?? []).map((f) => [f.id, f.title, f.source_ids.length]),
  );
  useLayoutEffect(() => {
    const row = strip.current;
    const selected = row?.querySelector<HTMLButtonElement>(
      '[aria-pressed="true"]',
    );
    if (!row) return;
    // Leave the active tab and the ends of the list fully opaque.
    const indicateOverflow = () => {
      const bounds = row.getBoundingClientRect();
      const item = selected?.getBoundingClientRect();
      row.toggleAttribute(
        "data-more-left",
        row.scrollLeft > 1 &&
          (!item || item.right <= bounds.left || item.left >= bounds.left + 16),
      );
      row.toggleAttribute(
        "data-more-right",
        row.scrollWidth - row.clientWidth - row.scrollLeft > 1 &&
          (!item ||
            item.left >= bounds.right ||
            item.right <= bounds.right - 16),
      );
    };
    // Scroll only the tab strip. The schedule can be midway down a long form.
    const reveal = () => {
      if (!selected) return indicateOverflow();
      const bounds = row.getBoundingClientRect();
      const item = selected.getBoundingClientRect();
      if (item.left < bounds.left || item.right > bounds.right) {
        // Keep a glimpse of adjacent folders on both sides when possible.
        row.scrollLeft +=
          item.left - bounds.left - (bounds.width - item.width) / 2;
      }
      indicateOverflow();
    };
    reveal();
    row.addEventListener("scroll", indicateOverflow);
    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(reveal)
        : undefined;
    observer?.observe(row);
    return () => {
      row.removeEventListener("scroll", indicateOverflow);
      observer?.disconnect();
    };
  }, [active, layout, state.sources.length]);
  return (
    <div ref={strip} className="folder-strip" role="group" aria-label="Папки">
      {[undefined, ...(state.folders ?? [])].map((f) => (
        <button
          key={f?.id ?? ""}
          disabled={
            limit !== undefined &&
            (f?.source_ids.length ?? state.sources.length) > limit
          }
          aria-pressed={active === (f?.id ?? "")}
          onClick={() => choose(f)}
        >
          <span className="folder-title">{f?.title ?? "Все чаты"}</span>
          <span className="folder-count" aria-hidden>
            {f?.source_ids.length ?? state.sources.length}
          </span>
        </button>
      ))}
    </div>
  );
}

export function FolderActions({ folder }: { folder?: Folder }) {
  const { go } = useApp();
  return (
    <div className={folder ? "folder-tools" : "folder-tools library-actions"}>
      {!folder && (
        <button onClick={() => go("Выбор чата")}>
          <PlusCircle size={19} />
          Добавить источник
        </button>
      )}
      <button onClick={() => go("Папка")}>
        <FolderPlus size={18} />
        Новая папка
      </button>
      {folder && (
        <button onClick={() => go("Папка", { key: folder.id })}>
          <Pencil size={16} />
          Изменить папку
        </button>
      )}
    </div>
  );
}

export function FilteredActions({
  shown,
  ids,
  allowed,
  update,
}: {
  shown: Source[];
  ids: string[];
  allowed: (s: Source) => boolean;
  update: (next: string[]) => void;
}) {
  const selected = new Set(ids);
  const visible = new Set(shown.map((s) => s.id));
  const additions = shown
    .filter((s) => !selected.has(s.id) && allowed(s))
    .map((s) => s.id);
  const tooMany = ids.length + additions.length > 500;
  return (
    <>
      <div className="folder-tools">
        <button
          disabled={!additions.length || tooMany}
          onClick={() => update([...ids, ...additions])}
        >
          Выбрать все
        </button>
        <button
          disabled={!ids.some((key) => visible.has(key))}
          onClick={() => update(ids.filter((key) => !visible.has(key)))}
        >
          Снять выбор
        </button>
      </div>
      {tooMany && (
        <small role="status">Максимум 500 чатов. Уточните поиск.</small>
      )}
    </>
  );
}

export function FolderEditor({ folderId }: { folderId?: string }) {
  const { state, dirty, save } = useApp();
  const [folder] = useState(() => state.folders.find((f) => f.id === folderId));
  const [title, setTitle] = useState(folder?.title ?? "");
  const [members, setMembers] = useState(folder?.source_ids ?? []);
  const [query, setQuery] = useState("");
  const current = new Map(state.sources.map((s) => [s.id, s]));
  const [pinned, setPinned] = useState(current);
  const selected = new Set(members);
  const changed = members.filter((key) => {
    const before = pinned.get(key),
      after = current.get(key);
    return (
      !before?.selection_version ||
      !after ||
      scope(state, [before]) !== scope(state, [after])
    );
  });
  function update(next: string[]) {
    dirty();
    const snapshot = new Map(pinned);
    for (const key of next) {
      const source = current.get(key);
      if (!selected.has(key) && source) snapshot.set(key, source);
    }
    setPinned(snapshot);
    setMembers(next);
  }
  if (folderId && !folder) return <p>Папка удалена</p>;
  const path = folder ? "/folders/" + id(folder.id) : "/folders";
  const shown = state.sources.filter((s) =>
    nameOf(s).toLowerCase().includes(query.trim().toLowerCase()),
  );
  const valid = title.trim() && members.length <= 500 && !changed.length;
  return (
    <>
      <div className="group folder-name">
        <label>
          Название папки
          <input
            value={title}
            maxLength={64}
            placeholder="Например, ВШЭ"
            onChange={(e) => {
              dirty();
              setTitle(e.target.value);
            }}
          />
        </label>
        {folder && (
          <button
            className="remove-folder"
            aria-label="Удалить папку"
            onClick={() =>
              save(
                path + "/delete",
                { version: folder.version },
                "Источники",
                "Удалить папку «" + folder.title + "»? Все чаты сохранятся.",
              )
            }
          >
            <Trash2 size={20} />
          </button>
        )}
      </div>
      <p>Чат может быть в нескольких папках. Расписания не изменятся.</p>
      <h2>
        Чаты в папке <span className="muted">{members.length} / 500</span>
      </h2>
      <div className="catalog-tools">
        <SearchField label="Поиск чатов" value={query} onChange={setQuery} />
        <FilteredActions
          shown={shown}
          ids={members}
          allowed={(s) => s.status !== "blocked"}
          update={update}
        />
      </div>
      <div className="group member-list">
        {shown.map((s) => (
          <Choice
            key={s.id}
            title={nameOf(s)}
            checked={selected.has(s.id)}
            description={
              changed.includes(s.id)
                ? "Источник изменился"
                : s.status === "blocked"
                  ? "Нет доступа"
                  : undefined
            }
            disabled={
              !selected.has(s.id) &&
              (members.length >= 500 || s.status === "blocked")
            }
            onChange={() => update(toggle(members, s.id))}
          />
        ))}
      </div>
      {!shown.length && (
        <p>{query ? "Ничего не найдено" : "Можно добавить чаты позже."}</p>
      )}
      <div className="batch-footer">
        {!!changed.length && (
          <>
            <p role="alert">
              Изменились или удалены чаты · {changed.length}. Уберите их и
              проверьте выбор.
            </p>
            <button
              className="link"
              onClick={() =>
                update(members.filter((key) => !changed.includes(key)))
              }
            >
              Убрать изменённые
            </button>
          </>
        )}
        <button
          className="primary"
          disabled={!valid}
          onClick={() =>
            save(
              path,
              {
                title: title.trim(),
                source_ids: members,
                selection_versions: Object.fromEntries(
                  members.map((key) => [
                    key,
                    pinned.get(key)?.selection_version,
                  ]),
                ),
                ...(folder ? { version: folder.version } : {}),
              },
              "Источники",
            )
          }
        >
          Сохранить
        </button>
      </div>
    </>
  );
}
