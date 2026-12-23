/**
 * People as every app shows them (``@amy-workspaice/suite/people``, AMY-197): a username
 * (assignee, @mention, comment author) becomes the name and photo from that member's own card
 * in Directory, and opens the card on click. Without Directory it is the plain username.
 *
 * Once, at start: ``configurePeople((names) => api.people(names))``, where the app's backend
 * serves ``GET /api/people/cards?u=`` (``DirectoryPeople.router`` in amy_common). Then anywhere:
 * ``<Person username="kim" />``, ``<Avatar username="kim" />``, ``usePerson("kim")`` or
 * ``personName("kim")`` for plain text. Lookups are batched and kept for the page's life.
 * Styles: ``@amy-workspaice/suite/people.css``.
 */
import { useSyncExternalStore } from "react";
import { useSuiteTheme, type SuiteTheme } from "./theme";
import "./people.css";

export type PersonInfo = { username: string; name: string; photo: string; card: string; title: string };
type Fetcher = (usernames: string[]) => Promise<Record<string, PersonInfo>>;

let fetcher: Fetcher | null = null;
const known = new Map<string, PersonInfo | null>();
const queued = new Set<string>();
const listeners = new Set<() => void>();
let timer: ReturnType<typeof setTimeout> | null = null;
let version = 0;

function changed(): void {
  version += 1;
  listeners.forEach((f) => f());
}

/** How this app asks its backend for people; call once before rendering. */
export function configurePeople(f: Fetcher): void {
  fetcher = f;
  if (queued.size) flushSoon();
}

function flushSoon(): void {
  if (timer || !fetcher) return;
  timer = setTimeout(async () => {
    timer = null;
    const names = [...queued];
    queued.clear();
    if (!names.length || !fetcher) return;
    try {
      const found = await fetcher(names);
      for (const n of names) known.set(n, found[n] ?? null);
    } catch {
      for (const n of names) known.set(n, null);
    }
    changed();
  }, 30);
}

function want(username: string): PersonInfo | null {
  const key = username.trim().replace(/^@/, "").toLowerCase();
  if (!key) return null;
  if (known.has(key)) return known.get(key) ?? null;
  if (!queued.has(key)) {
    queued.add(key);
    flushSoon();
  }
  return null;
}

function subscribe(f: () => void): () => void {
  listeners.add(f);
  return () => listeners.delete(f);
}

/** The member's card info, or null until it loads (or without Directory). */
export function usePerson(username: string | null | undefined): PersonInfo | null {
  useSyncExternalStore(subscribe, () => version);
  return username ? want(username) : null;
}

/** The name to show for a username right now (the username until the card loads). */
export function personName(username: string): string {
  return want(username)?.name || username;
}

function origin(suite: SuiteTheme | null, app: string): string | null {
  const ports = suite?.apps?.[app];
  if (!ports) return null;
  const secure = location.protocol === "https:" && ports.https_port;
  const port = secure ? ports.https_port : ports.port;
  return port ? `${secure ? "https:" : "http:"}//${location.hostname}:${port}` : null;
}

/** Where a page of another app opens (``path`` like ``/?task=WEB-12``): through Home, which
 * signs the person in, else the app's own address; null when the app isn't installed. */
export function appLink(suite: SuiteTheme | null, app: string, path: string): string | null {
  if (!suite?.apps?.[app]) return null;
  const home = origin(suite, "home");
  if (home) return `${home}/open/${encodeURIComponent(app)}?path=${encodeURIComponent(path)}`;
  const direct = origin(suite, app);
  return direct ? `${direct}${path}` : null;
}

/** Where a member's card opens: through Home (which signs the person in), else Directory. */
export function personLink(suite: SuiteTheme | null, username: string): string | null {
  return appLink(suite, "directory", `/member/${encodeURIComponent(username.toLowerCase())}`);
}

export function initials(text: string): string {
  const words = text.replace(/[@._-]+/g, " ").trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words[0][0] + words[words.length - 1][0] : (words[0] ?? "?").slice(0, 2);
  return letters.toUpperCase();
}

export function hue(text: string): number {
  let h = 0;
  for (const c of text.toLowerCase()) h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}

/** A round photo, or initials on a colour made from the username. */
export function Avatar({ username, size = 22 }: { username: string; size?: number }) {
  const p = usePerson(username);
  const label = p?.name || username;
  const style = { width: size, height: size, fontSize: Math.round(size * 0.42) };
  if (p?.photo) return <img className="suite-avatar" src={p.photo} alt="" style={style} />;
  return (
    <span className="suite-avatar" aria-hidden="true" style={{ ...style, background: `hsl(${hue(username)} 45% 42%)` }}>
      {initials(label)}
    </span>
  );
}

/** A person by username: photo and name, opening their Directory card when there is one. */
export function Person({
  username,
  avatar = true,
  size = 20,
  link = true,
  className = "",
}: {
  username: string;
  avatar?: boolean;
  size?: number;
  link?: boolean;
  className?: string;
}) {
  const p = usePerson(username);
  const suite = useSuiteTheme();
  const name = p?.name || username;
  const title = [`@${username}`, p?.title].filter(Boolean).join(" · ");
  const body = (
    <>
      {avatar && <Avatar username={username} size={size} />}
      <span className="suite-person-name">{name}</span>
    </>
  );
  const href = link && p ? personLink(suite, username) : null;
  const cls = `suite-person ${className}`.trim();
  if (href)
    return (
      <a className={cls} href={href} target="_blank" rel="noreferrer" title={`${title} · Open in Directory`} onClick={(e) => e.stopPropagation()}>
        {body}
      </a>
    );
  return (
    <span className={cls} title={title}>
      {body}
    </span>
  );
}
