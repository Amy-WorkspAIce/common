import assert from "node:assert/strict";
import { test } from "node:test";
import { fingerprint, sharedStream, type Emit, type LiveEnv } from "./live.ts";

type Entry = { cb: () => Promise<unknown>; resolve: (v: unknown) => void; reject: (e: unknown) => void };

function fakeLocks() {
  let holder: Entry | null = null;
  const queue: Entry[] = [];
  const abortError = () => Object.assign(new Error("aborted"), { name: "AbortError" });
  const grant = (e: Entry) => {
    holder = e;
    void e.cb().then((v) => {
      if (holder === e) {
        holder = null;
        e.resolve(v);
        const next = queue.shift();
        if (next) grant(next);
      }
    });
  };
  return {
    request(_name: string, options: { steal?: boolean; signal?: AbortSignal }, cb: () => Promise<unknown>) {
      return new Promise((resolve, reject) => {
        const e: Entry = { cb, resolve, reject };
        if (options.steal && holder) {
          const old = holder;
          holder = null;
          old.reject(abortError());
          grant(e);
        } else if (!holder) grant(e);
        else {
          queue.push(e);
          options.signal?.addEventListener("abort", () => {
            const i = queue.indexOf(e);
            if (i >= 0) {
              queue.splice(i, 1);
              reject(abortError());
            }
          });
        }
      });
    },
  };
}

function fakeBus() {
  const members = new Set<{ onmessage: ((ev: { data: unknown }) => void) | null }>();
  return (_name: string) => {
    const me = {
      onmessage: null as ((ev: { data: unknown }) => void) | null,
      postMessage(data: unknown) {
        for (const m of members) if (m !== me) queueMicrotask(() => m.onmessage?.({ data: structuredClone(data) }));
      },
      close() {
        members.delete(me);
      },
    };
    members.add(me);
    return me;
  };
}

class Page extends EventTarget {
  visibilityState = "hidden";
}

const tick = () => new Promise((r) => setTimeout(r, 5));

function tabs(count: number) {
  const locks = fakeLocks();
  const bus = fakeBus();
  let clock = 0;
  const opened: number[] = [];
  const emits: (Emit<string> | null)[] = [];
  const pages: Page[] = [];
  const streams = Array.from({ length: count }, (_, i) => {
    const page = new Page();
    pages.push(page);
    emits.push(null);
    const env: LiveEnv = { locks, channel: bus, page, now: () => clock, retry: 1, stale: 100 };
    return sharedStream<string>("docs:test", async (emit, signal) => {
      opened.push(i);
      emits[i] = emit;
      await new Promise<void>((r) => signal.addEventListener("abort", () => r()));
      emits[i] = null;
    }, env);
  });
  return { streams, opened, emits, pages, advance: (ms: number) => (clock += ms) };
}

test("several tabs share one connection and all get every event", async () => {
  const t = tabs(3);
  const got: string[][] = [[], [], []];
  t.streams.forEach((s, i) => s.subscribe((e) => got[i].push(e)));
  t.streams[0].subscribe(() => {});
  await tick();
  assert.deepEqual(t.opened, [0]);
  t.emits[0]!("changed");
  await tick();
  assert.deepEqual(got, [["changed"], ["changed"], ["changed"]]);
});

test("when the tab holding the connection closes, another takes over", async () => {
  const t = tabs(2);
  const got: string[] = [];
  const stop = t.streams[0].subscribe(() => {});
  t.streams[1].subscribe((e) => got.push(e));
  await tick();
  stop();
  await tick();
  assert.deepEqual(t.opened, [0, 1]);
  assert.equal(t.emits[0], null);
  t.emits[1]!("after");
  await tick();
  assert.deepEqual(got, ["after"]);
});

test("a tab coming into view takes over from a silent one, and only then", async () => {
  const t = tabs(2);
  t.streams.forEach((s) => s.subscribe(() => {}));
  await tick();
  t.pages[1].visibilityState = "visible";
  t.pages[1].dispatchEvent(new Event("visibilitychange"));
  await tick();
  assert.deepEqual(t.opened, [0]);
  t.advance(1000);
  t.pages[1].dispatchEvent(new Event("visibilitychange"));
  await tick();
  assert.equal(t.streams[1].leading(), true);
  assert.equal(t.streams[0].leading(), false);
  assert.deepEqual(t.opened, [0, 1]);
});

test("without Web Locks each tab connects on its own", async () => {
  let opened = 0;
  const s = sharedStream<string>("x", async (_emit, signal) => {
    opened++;
    await new Promise<void>((r) => signal.addEventListener("abort", () => r()));
  }, { locks: null, channel: null, retry: 1 });
  const stop = s.subscribe(() => {});
  await tick();
  assert.equal(opened, 1);
  stop();
});

test("fingerprints tell keys apart without containing them", () => {
  assert.notEqual(fingerprint("amy-one"), fingerprint("amy-two"));
  assert.ok(!fingerprint("amy-secret").includes("secret"));
});
