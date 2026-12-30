import { afterEach, expect, it, vi } from "vitest";
import { AvatarQueue } from "./avatars";

afterEach(() => vi.unstubAllGlobals());

it("limits batches, abandons filtered rows, reuses loaded images and cancels in-flight reads", async () => {
  const visible = new Map<Element, () => void>();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(
        private callback: (
          rows: { target: Element; isIntersecting: boolean }[],
        ) => void,
      ) {}
      observe(target: Element) {
        visible.set(target, () =>
          this.callback([{ target, isIntersecting: true }]),
        );
      }
      unobserve(target: Element) {
        visible.delete(target);
      }
      disconnect() {
        visible.clear();
      }
    },
  );
  const image = "/9j/2Q==";
  const calls: string[][] = [];
  let release!: () => void;
  let signal: AbortSignal | undefined;
  vi.stubGlobal("fetch", async (path: string, opts: RequestInit) => {
    expect(path).toBe("/api/avatars");
    const { source_ids } = JSON.parse(opts.body as string);
    calls.push(source_ids);
    signal = opts.signal!;
    await new Promise<void>((resolve) => {
      release = resolve;
    });
    return Response.json(
      Object.fromEntries(source_ids.map((id: string) => [id, image])),
    );
  });
  const queue = new AvatarQueue("a".repeat(64), "stamp");
  const receive = vi.fn();
  const tiles = Array.from({ length: 100 }, () =>
    document.createElement("span"),
  );
  const stops = tiles.map((el, i) => queue.watch(el, String(i), receive));
  tiles.slice(0, 39).forEach((el) => visible.get(el)!());
  stops[1]?.();
  expect(calls.length).toBe(0);
  await vi.waitFor(() => expect(calls.length).toBe(1));
  expect(calls.map((x) => x.length)).toEqual([20]);
  expect(calls[0]).not.toContain("1");
  stops[0]?.();
  release();
  await vi.waitFor(() => expect(calls.map((x) => x.length)).toEqual([20, 18]));
  expect(receive).toHaveBeenCalledTimes(19);
  const cached = vi.fn();
  queue.watch(document.createElement("span"), "2", cached);
  expect(cached).toHaveBeenCalledWith("data:image/jpeg;base64," + image);
  stops.slice(2).forEach((stop) => stop?.());
  expect(signal?.aborted).toBe(true);
  release();
  await new Promise((resolve) => setTimeout(resolve, 1));
  expect(receive).toHaveBeenCalledTimes(19);
  expect(calls.length).toBe(2);
});
