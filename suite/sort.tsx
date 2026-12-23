import { useCallback, useState } from "react";
import { Icon } from "./icons";
import "./sort.css";

/**
 * One way to sort a list of files everywhere in the suite (AMY-189, AMY-212): the same choices,
 * the same default directions and the same order as the files API (amy_common.files.sort_items)
 * and Home's Files page. An app shows `SortControl` above its own list and asks its server for
 * `?sort=&dir=` (`sortParams`), or sorts rows it already has with `sortList`.
 */
export type ListSort = "updated" | "name" | "kind" | "app" | "updated_by";
export type SortDir = "" | "asc" | "desc";
export type SortChoice = { sort: ListSort; dir: SortDir };

export const SORT_LABELS: Record<ListSort, string> = {
  updated: "Last changed",
  name: "Name",
  kind: "Type",
  app: "App",
  updated_by: "Changed by",
};

export const DEFAULT_SORT: SortChoice = { sort: "updated", dir: "" };

/** Newest first by default; other fields A to Z. */
export function isDescending(choice: SortChoice): boolean {
  return (choice.dir || (choice.sort === "updated" ? "desc" : "asc")) === "desc";
}

/** Query parameters for the files API or an app's own list, empty for the default order. */
export function sortParams(choice: SortChoice): Record<string, string> {
  if (choice.sort === "updated" && !choice.dir) return {};
  return choice.dir ? { sort: choice.sort, dir: choice.dir } : { sort: choice.sort };
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/** Sort rows in the browser exactly as the server would. Rows without the field go last. */
export function sortList<T>(rows: T[], choice: SortChoice, field: (row: T, sort: ListSort) => string | number | null | undefined, name: (row: T) => string): T[] {
  const desc = isDescending(choice);
  const byName = [...rows].sort((a, b) => collator.compare(name(a), name(b)));
  const known = byName.filter((r) => {
    const v = field(r, choice.sort);
    return v !== null && v !== undefined && v !== "";
  });
  const missing = byName.filter((r) => !known.includes(r));
  known.sort((a, b) => {
    const x = field(a, choice.sort)!;
    const y = field(b, choice.sort)!;
    const order = typeof x === "number" && typeof y === "number" ? x - y : collator.compare(String(x), String(y));
    return desc ? -order : order;
  });
  return [...known, ...missing];
}

function fromUrl(choices: ListSort[]): SortChoice | null {
  const p = new URLSearchParams(location.search);
  const sort = p.get("sort") as ListSort | null;
  if (!sort || !choices.includes(sort)) return null;
  const dir = p.get("dir");
  return { sort, dir: dir === "asc" || dir === "desc" ? dir : "" };
}

function fromStorage(key: string, choices: ListSort[]): SortChoice | null {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? "null") as SortChoice | null;
    return saved && choices.includes(saved.sort) ? { sort: saved.sort, dir: saved.dir === "asc" || saved.dir === "desc" ? saved.dir : "" } : null;
  } catch {
    return null;
  }
}

/**
 * The order a list is shown in: from the address (`?sort=&dir=`, so a link keeps it), else the
 * person's last choice in this browser, else newest first. Choosing saves it and updates the
 * address without a reload.
 */
export function useListSort(storageKey: string, choices: ListSort[]): [SortChoice, (next: SortChoice) => void] {
  const [choice, setChoice] = useState<SortChoice>(() => fromUrl(choices) ?? fromStorage(storageKey, choices) ?? DEFAULT_SORT);
  const choose = useCallback(
    (next: SortChoice) => {
      setChoice(next);
      try {
        localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {}
      const url = new URL(location.href);
      if (next.sort === "updated" && !next.dir) {
        url.searchParams.delete("sort");
        url.searchParams.delete("dir");
      } else {
        url.searchParams.set("sort", next.sort);
        if (next.dir) url.searchParams.set("dir", next.dir);
        else url.searchParams.delete("dir");
      }
      history.replaceState(history.state, "", url);
    },
    [storageKey],
  );
  return [choice, choose];
}

/** "Sort [Last changed v] [down]": the choice, and a button that flips the direction. */
export function SortControl({ value, onChange, choices, id = "list-sort" }: { value: SortChoice; onChange: (next: SortChoice) => void; choices: ListSort[]; id?: string }) {
  const desc = isDescending(value);
  return (
    <div className="amy-sort">
      <label className="amy-sort-label" htmlFor={id}>
        Sort
      </label>
      <select id={id} value={value.sort} onChange={(e) => onChange({ sort: e.target.value as ListSort, dir: "" })}>
        {choices.map((c) => (
          <option key={c} value={c}>
            {SORT_LABELS[c]}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="secondary amy-sort-dir"
        aria-label={desc ? "Descending: click for ascending" : "Ascending: click for descending"}
        title={value.sort === "updated" ? (desc ? "Newest first" : "Oldest first") : desc ? "Z to A" : "A to Z"}
        onClick={() => onChange({ sort: value.sort, dir: desc ? "asc" : "desc" })}
      >
        <Icon name={desc ? "down" : "up"} />
      </button>
    </div>
  );
}
