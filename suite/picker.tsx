/**
 * A name box that suggests people as you type (AMY-159): ``@amy-workspaice/suite/picker``.
 *
 * Every hub account that can use the app is a choice, not only people who already opened it:
 * the app's backend serves ``GET /api/people/suggest?q=`` (``PeopleSuggest`` in amy_common, or
 * ``Sharing`` and ``DirectoryPeople.router(..., identity=)`` which include it).
 *
 *     <PersonPicker search={suggestFrom(api.raw)} value={who} onChange={setWho}
 *                   onPick={(username) => add(username)} exclude={[owner, ...shared]} />
 *
 * Keyboard: arrows move, Enter picks, Esc closes. Enter on a name that matches nobody shows
 * "No one called …" instead of submitting the form. Styles: ``@amy-workspaice/suite/people.css``.
 */
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { hue, initials } from "./people";
import { pickerKey } from "./pickerkeys";

export type Suggestion = { username: string; role: string; name?: string; photo?: string };
export type Search = (q: string) => Promise<Suggestion[]>;

const SHOW = 8;
const WAIT_MS = 150;

/** A search that asks the app's own ``/api/people/suggest`` through its fetch wrapper. */
export function suggestFrom(raw: (path: string) => Promise<Response>): Search {
  return async (q) => {
    const r = await raw(`/api/people/suggest?q=${encodeURIComponent(q)}&limit=${SHOW}`);
    const out = (await r.json()) as { people?: Suggestion[] };
    return out.people ?? [];
  };
}

function Marked({ text, needle }: { text: string; needle: string }) {
  const at = needle ? text.toLowerCase().indexOf(needle.toLowerCase()) : -1;
  if (at < 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, at)}
      <b>{text.slice(at, at + needle.length)}</b>
      {text.slice(at + needle.length)}
    </>
  );
}

function Face({ p }: { p: Suggestion }) {
  if (p.photo) return <img className="suite-avatar" src={p.photo} alt="" style={{ width: 24, height: 24 }} />;
  return (
    <span className="suite-avatar" aria-hidden="true" style={{ width: 24, height: 24, fontSize: 10, background: `hsl(${hue(p.username)} 45% 42%)` }}>
      {initials(p.name || p.username)}
    </span>
  );
}

export function PersonPicker({
  search,
  value,
  onChange,
  onPick,
  exclude = [],
  placeholder = "Name or username",
  label = "Person",
  disabled = false,
  autoFocus = false,
}: {
  search: Search;
  value: string;
  onChange: (text: string) => void;
  onPick: (username: string) => void;
  exclude?: (string | null | undefined)[];
  placeholder?: string;
  label?: string;
  disabled?: boolean;
  autoFocus?: boolean;
}) {
  const id = useId();
  const [found, setFound] = useState<Suggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [failed, setFailed] = useState(false);
  const [missing, setMissing] = useState("");
  const asked = useRef(0);
  const needle = value.trim().replace(/^@/, "");
  const skip = new Set(exclude.filter(Boolean).map((x) => String(x).toLowerCase()));
  const shown = found.filter((p) => !skip.has(p.username.toLowerCase())).slice(0, SHOW);

  useEffect(() => {
    if (!needle) {
      setFound([]);
      return;
    }
    const n = ++asked.current;
    const t = setTimeout(() => {
      search(needle)
        .then((people) => {
          if (n !== asked.current) return;
          setFound(people);
          setFailed(false);
          setActive(0);
        })
        .catch(() => n === asked.current && setFailed(true));
    }, WAIT_MS);
    return () => clearTimeout(t);
  }, [needle, search]);

  function pick(p: Suggestion) {
    onPick(p.username);
    setOpen(false);
    setMissing("");
  }

  function onKey(e: KeyboardEvent<HTMLInputElement>) {
    const r = pickerKey(e.key, { needle, shown, open, active, failed });
    if (r.prevent) e.preventDefault();
    if (r.stop) e.stopPropagation();
    if (r.open !== undefined) setOpen(r.open);
    if (r.active !== undefined) setActive(r.active);
    if (r.missing !== undefined) setMissing(r.missing);
    if (r.pick !== undefined && shown[r.pick]) pick(shown[r.pick]);
  }

  const listId = `${id}-list`;
  const expanded = open && !!needle && shown.length > 0;
  return (
    <div className="suite-picker">
      <input
        role="combobox"
        aria-label={label}
        aria-autocomplete="list"
        aria-expanded={expanded}
        aria-controls={listId}
        aria-activedescendant={expanded ? `${id}-${active}` : undefined}
        autoComplete="off"
        autoFocus={autoFocus}
        disabled={disabled}
        placeholder={placeholder}
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
          setMissing("");
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 120)}
        onKeyDown={onKey}
      />
      {expanded && (
        <ul className="suite-picker-list" id={listId} role="listbox" aria-label={label}>
          {shown.map((p, i) => (
            <li
              key={p.username}
              id={`${id}-${i}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? "active" : undefined}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(p);
              }}
            >
              <Face p={p} />
              <span className="suite-picker-text">
                <span className="suite-picker-user">
                  <Marked text={p.username} needle={needle} />
                </span>
                {p.name && p.name.toLowerCase() !== p.username.toLowerCase() && (
                  <span className="suite-picker-name">{p.name}</span>
                )}
              </span>
              {(p.role === "admin" || p.role === "bot") && <span className="suite-picker-tag">{p.role}</span>}
            </li>
          ))}
        </ul>
      )}
      {missing && (
        <p className="suite-picker-missing" role="status">
          No one called “{missing}”. Pick a name from the list.
        </p>
      )}
    </div>
  );
}
