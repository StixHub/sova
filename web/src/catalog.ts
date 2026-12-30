import type { Dialog } from "./api";

export const chatKinds = [
  "Все",
  "Группы",
  "Каналы",
  "Личные",
  "Боты",
  "Архив",
] as const;
export type ChatKind = (typeof chatKinds)[number];

const keys = "qwertyuiop[]asdfghjkl;'zxcvbnm,.";
const letters = "йцукенгшщзхъфывапролджэячсмитьбю";
const alternate = new Map(
  [...keys].flatMap(
    (key, index) =>
      [
        [key, letters[index]],
        [letters[index], key],
      ] as const,
  ),
);

const fold = (s: string) =>
  s
    .normalize("NFKC")
    .toLowerCase()
    .replaceAll("ё", "е")
    .replace(/[^\p{L}\p{N}_]+/gu, " ")
    .trim();

export function indexCatalog(dialogs: Dialog[]) {
  return dialogs.map((row) => {
    const title = fold(row.title);
    const handle = fold(row.username ?? "");
    const type: ChatKind = row.bot
      ? "Боты"
      : row.kind === "private"
        ? "Личные"
        : row.kind === "channel"
          ? "Каналы"
          : "Группы";
    return { row, type, title, handle, words: title + " " + handle };
  });
}

// Match the complete inventory, including rows not currently mounted. Never send
// typed queries, usernames or the in-memory search index to an external service.
export function searchCatalog(
  index: ReturnType<typeof indexCatalog>,
  query: string,
  type: ChatKind,
) {
  const members =
    type === "Все"
      ? index
      : index.filter((r) =>
          type === "Архив" ? r.row.archived : r.type === type,
        );
  const handleOnly = query.trimStart().startsWith("@");
  function match(q: string) {
    const parts = q.split(" ");
    const exact: Dialog[] = [],
      starts: Dialog[] = [],
      rest: Dialog[] = [];
    for (const { row, title, handle, words } of members) {
      const field = handleOnly ? handle : words;
      if (!parts.every((word) => field.includes(word))) continue;
      if (handle === q || (!handleOnly && title === q)) exact.push(row);
      else if (handle.startsWith(q) || (!handleOnly && title.startsWith(q)))
        starts.push(row);
      else rest.push(row);
    }
    return [...exact, ...starts, ...rest];
  }
  const q = fold(query);
  if (!q) {
    const raw = query.trim();
    return members
      .filter(
        (r) => !raw || (raw === "@" ? r.handle : r.row.title.includes(raw)),
      )
      .map((r) => r.row);
  }
  const matches = match(q);
  if (matches.length || handleOnly || q.length < 3) return matches;
  const swapped = fold(
    [...query.toLowerCase()].map((c) => alternate.get(c) ?? c).join(""),
  );
  return swapped && swapped !== q ? match(swapped) : matches;
}
