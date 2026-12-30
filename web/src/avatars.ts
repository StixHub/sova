import { useEffect, useMemo, useRef, useState } from "react";
import { api, type State } from "./api";

type Receiver = (value: string) => void;

// One queue per signed-in app and Telegram inventory, never shared across tabs.
export class AvatarQueue {
  private cache = new Map<string, string>();
  private targets = new Map<
    Element,
    { id: string; show: Receiver; visible: boolean }
  >();
  private observer?: IntersectionObserver;
  private active?: AbortController;
  private timer?: number;
  constructor(
    private revision: string,
    private updated_at: string,
  ) {}

  watch(target: Element, id: string, show: Receiver) {
    if (this.cache.has(id)) {
      show(this.cache.get(id)!);
      return;
    }
    const observer = (this.observer ??= new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const row = this.targets.get(entry.target);
          if (row) row.visible = entry.isIntersecting;
        }
        this.schedule();
      },
      { rootMargin: "0px" },
    ));
    this.targets.set(target, { id, show, visible: false });
    observer.observe(target);
    return () => {
      this.targets.delete(target);
      observer.unobserve(target);
      if (!this.targets.size) {
        window.clearTimeout(this.timer);
        observer.disconnect();
        this.active?.abort();
      }
    };
  }
  private schedule() {
    if (this.active) return;
    window.clearTimeout(this.timer);
    // Let kinetic scrolling and live search settle before asking Telegram.
    this.timer = window.setTimeout(() => void this.flush(), 200);
  }
  private async flush() {
    const ids = new Set<string>();
    for (const entry of this.targets.values()) {
      if (entry.visible && !this.cache.has(entry.id)) ids.add(entry.id);
      if (ids.size >= 20) break;
    }
    if (!ids.size) return;
    const controller = (this.active = new AbortController());
    try {
      const data = await api<Record<string, string>>(
        "/avatars",
        {
          small: true,
          source_ids: [...ids],
          revision: this.revision,
          updated_at: this.updated_at,
        },
        controller.signal,
      ).catch(() => null);
      if (controller.signal.aborted) return;
      for (const id of ids) {
        const value = data?.[id];
        const src =
          typeof value === "string" &&
          value.length <= 43700 &&
          value.startsWith("/9j/")
            ? "data:image/jpeg;base64," + value
            : "";
        this.cache.set(id, src);
        for (const [target, row] of this.targets)
          if (row.id === id) {
            row.show(src);
            this.observer?.unobserve(target);
            this.targets.delete(target);
          }
        if (this.cache.size > 160)
          this.cache.delete(this.cache.keys().next().value!);
      }
    } finally {
      this.active = undefined;
      if (this.targets.size) this.schedule();
    }
  }
}

export function useAvatars(state?: State) {
  const info =
    state?.mode === "personal" && state.connected
      ? state.account_catalog
      : null;
  const revision =
    info?.status === "ready" && info.linked ? info.revision : undefined;
  const stamp = info?.updated_at;
  return useMemo(
    () =>
      revision && stamp && window.IntersectionObserver
        ? new AvatarQueue(revision, stamp)
        : undefined,
    [revision, stamp],
  );
}

export function useAvatar(queue?: AvatarQueue, id?: string) {
  const ref = useRef<HTMLSpanElement>(null);
  const [photo, set] = useState<{
    queue: AvatarQueue;
    id: string;
    src: string;
  }>();
  useEffect(() => {
    set(undefined);
    if (queue && id && ref.current)
      return queue.watch(ref.current, id, (src) => set({ queue, id, src }));
  }, [queue, id]);
  return {
    ref,
    src: photo && photo.queue === queue && photo.id === id ? photo.src : "",
    forget: () => set(undefined),
  };
}
