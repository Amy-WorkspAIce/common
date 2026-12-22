/**
 * Live updates that don't run a browser out of connections.
 *
 * Browsers allow six HTTP/1.1 connections per server, shared by every tab, and each open
 * server-sent event stream holds one for good. With a stream per tab (or several per page), a
 * few open tabs leave nothing for ordinary requests and pages stall.
 *
 * `sharedStream` keeps one stream per browser for each app: the tab holding a Web Lock opens it
 * and passes every event to the other tabs over a BroadcastChannel. When that tab closes, the
 * lock passes to another tab, which opens the stream. A tab that comes into view takes over if
 * it hasn't heard from the one holding the stream for a while (a frozen background tab).
 * Without Web Locks or BroadcastChannel, each tab opens its own stream.
 */

export type Emit<E> = (event: E | null) => void;
export type Connect<E> = (emit: Emit<E>, signal: AbortSignal) => Promise<void>;
export type SharedStream<E> = { subscribe(listener: (event: E) => void): () => void; leading(): boolean };

type LockManager = {
  request(name: string, options: { steal?: boolean; signal?: AbortSignal }, callback: () => Promise<unknown>): Promise<unknown>;
};
type Channel = {
  postMessage(message: unknown): void;
  close(): void;
  onmessage: ((ev: { data: unknown }) => void) | null;
};
export type LiveEnv = {
  locks?: LockManager | null;
  channel?: ((name: string) => Channel) | null;
  page?: Pick<EventTarget, "addEventListener"> & { visibilityState?: string };
  now?: () => number;
  retry?: number;
  stale?: number;
};

type Message<E> = { t: "event"; e: E } | { t: "alive" };

const RETRY = 3000;
const STALE = 20000;

function defaultEnv(): LiveEnv {
  const nav = typeof navigator === "undefined" ? undefined : (navigator as Navigator & { locks?: LockManager });
  return {
    locks: nav?.locks ?? null,
    channel: typeof BroadcastChannel === "undefined" ? null : (name) => new BroadcastChannel(name) as unknown as Channel,
    page: typeof document === "undefined" ? undefined : document,
  };
}

/**
 * One live stream per browser for `name` (put something in it that tells accounts apart, so
 * two people signed in on one browser never share). `connect` runs one connection until it
 * ends or `signal` aborts, calling `emit(event)` for each event and `emit(null)` for a
 * keep-alive; it is called again after a pause when it ends.
 */
export function sharedStream<E>(name: string, connect: Connect<E>, env: LiveEnv = defaultEnv()): SharedStream<E> {
  const locks = env.locks ?? null;
  const makeChannel = env.channel ?? null;
  const now = env.now ?? Date.now;
  const retry = env.retry ?? RETRY;
  const stale = env.stale ?? STALE;
  const listeners = new Set<(event: E) => void>();

  let running = false;
  let leader = false;
  let channel: Channel | null = null;
  let release: (() => void) | null = null;
  let connection: AbortController | null = null;
  let waiting: AbortController | null = null;
  let heard = now();

  const deliver = (event: E) => listeners.forEach((l) => l(event));
  const post = (message: Message<E>) => {
    try {
      channel?.postMessage(message);
    } catch {}
  };

  async function lead(): Promise<void> {
    leader = true;
    const held = new Promise<void>((resolve) => (release = resolve));
    post({ t: "alive" });
    void (async () => {
      while (leader) {
        connection = new AbortController();
        const signal = connection.signal;
        try {
          await connect((event) => {
            if (!leader || signal.aborted) return;
            heard = now();
            if (event === null) post({ t: "alive" });
            else {
              deliver(event);
              post({ t: "event", e: event });
            }
          }, signal);
        } catch {}
        if (leader) await new Promise((r) => setTimeout(r, retry));
      }
    })();
    await held;
  }

  function resign() {
    leader = false;
    connection?.abort();
    connection = null;
    const r = release;
    release = null;
    r?.();
  }

  function queue(steal = false) {
    if (!locks || !running) return;
    waiting?.abort();
    const ask = steal ? null : new AbortController();
    waiting = ask;
    const lockName = `amy-live:${name}`;
    const options = steal ? { steal: true } : { signal: ask!.signal };
    let granted = false;
    locks
      .request(lockName, options, async () => {
        granted = true;
        if (waiting === ask) waiting = null;
        if (!running) return;
        await lead();
      })
      .catch((e: unknown) => {
        const stolen = granted && leader && (e as { name?: string })?.name === "AbortError";
        if (stolen) {
          resign();
          queue();
        }
      });
  }

  function start() {
    if (running) return;
    running = true;
    heard = now();
    if (!locks || !makeChannel) {
      void lead();
      return;
    }
    channel = makeChannel(`amy-live:${name}`);
    channel.onmessage = (ev) => {
      const m = ev.data as Message<E> | null;
      if (!m || leader) return;
      heard = now();
      if (m.t === "event") deliver(m.e);
    };
    queue();
  }

  function stop() {
    if (!running) return;
    running = false;
    waiting?.abort();
    waiting = null;
    resign();
    channel?.close();
    channel = null;
  }

  let paused = false;
  env.page?.addEventListener("visibilitychange", () => {
    if (running && !leader && env.page?.visibilityState === "visible" && now() - heard > stale) queue(true);
  });
  env.page?.addEventListener("pagehide", () => {
    if (running) {
      stop();
      paused = true;
    }
  });
  env.page?.addEventListener("pageshow", () => {
    if (paused && listeners.size) {
      paused = false;
      start();
    }
  });

  return {
    subscribe(listener) {
      listeners.add(listener);
      start();
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) stop();
      };
    },
    leading: () => leader,
  };
}

/**
 * A `Connect` for a server-sent event stream read with fetch (EventSource can't send an
 * Authorization header). `open` starts the request; each `data:` message is parsed as JSON and
 * comment lines (the server's pings) count as keep-alives.
 */
export function eventStream<E>(open: (signal: AbortSignal) => Promise<Response>): Connect<E> {
  return async (emit, signal) => {
    const resp = await open(signal);
    if (!resp.body) return;
    const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      buffer += value;
      let end: number;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const data = chunk
          .split("\n")
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trim())
          .join("\n");
        if (!data) {
          emit(null);
          continue;
        }
        try {
          emit(JSON.parse(data) as E);
        } catch {}
      }
    }
  };
}

/** A short tag for a secret (an API key or session) to tell accounts apart in `sharedStream`
 * names without putting the secret itself in a lock or channel name. */
export function fingerprint(secret: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < secret.length; i++) {
    h ^= secret.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(36);
}
