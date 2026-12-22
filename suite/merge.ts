/**
 * Three-way merge of two edits to one list (a document's blocks, a deck's elements, rows):
 * `base` is what both sides started from, `theirs` is someone else's version (Amy's edit, a
 * save from another tab) and `mine` is what's open here, with edits not saved yet. The plan
 * says how to change `mine` so it has their changes too, without losing anything of mine.
 *
 * Their changes are found as runs of `base` they replaced; each run is placed in `mine` by the
 * items around it. When mine also changed an item in the run, that's a conflict: with
 * "mine" it's left as it is here (theirs stays in history), with "theirs" their run replaces
 * mine between the nearest untouched neighbours.
 */

export type Edit<T> = { from: number; to: number; items: T[] };
export type MergePlan<T> = { edits: Edit<T>[]; conflicts: number };
export type ConflictRule = "mine" | "theirs";

type Hunk = { aFrom: number; aTo: number; bFrom: number; bTo: number };

const MAX_TABLE = 4_000_000;

/** Runs where `a` and `b` differ, in order. */
export function diff<T>(a: T[], b: T[], same: (x: T, y: T) => boolean): Hunk[] {
  let start = 0;
  while (start < a.length && start < b.length && same(a[start], b[start])) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && same(a[endA - 1], b[endB - 1])) {
    endA--;
    endB--;
  }
  const n = endA - start;
  const m = endB - start;
  if (n === 0 && m === 0) return [];
  if (n === 0 || m === 0 || n * m > MAX_TABLE) return [{ aFrom: start, aTo: endA, bFrom: start, bTo: endB }];

  const w = m + 1;
  const table = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i * w + j] = same(a[start + i], b[start + j])
        ? table[(i + 1) * w + j + 1] + 1
        : Math.max(table[(i + 1) * w + j], table[i * w + j + 1]);
    }
  }
  const hunks: Hunk[] = [];
  let i = 0;
  let j = 0;
  let open: Hunk | null = null;
  const flush = () => {
    if (open) hunks.push(open);
    open = null;
  };
  while (i < n || j < m) {
    if (i < n && j < m && same(a[start + i], b[start + j])) {
      flush();
      i++;
      j++;
      continue;
    }
    if (!open) open = { aFrom: start + i, aTo: start + i, bFrom: start + j, bTo: start + j };
    if (j < m && (i === n || table[i * w + j + 1] >= table[(i + 1) * w + j])) {
      j++;
      open.bTo = start + j;
    } else {
      i++;
      open.aTo = start + i;
    }
  }
  flush();
  return hunks;
}

/** For each item of `a`, the index of the same item in `b`, or -1 where `b` changed it. */
export function matches<T>(a: T[], b: T[], same: (x: T, y: T) => boolean): number[] {
  const at = new Array<number>(a.length).fill(-1);
  let shift = 0;
  let next = 0;
  for (const h of diff(a, b, same)) {
    for (let k = next; k < h.aFrom; k++) at[k] = k + shift;
    shift += h.bTo - h.bFrom - (h.aTo - h.aFrom);
    next = h.aTo;
  }
  for (let k = next; k < a.length; k++) at[k] = k + shift;
  return at;
}

/** Split runs that replace as many items as they remove into one run per item, so a change to
 * one item doesn't collide with an edit to its neighbour. */
function pairUp(hunks: Hunk[]): Hunk[] {
  const out: Hunk[] = [];
  for (const h of hunks) {
    const len = h.aTo - h.aFrom;
    if (len > 1 && len === h.bTo - h.bFrom) {
      for (let k = 0; k < len; k++) out.push({ aFrom: h.aFrom + k, aTo: h.aFrom + k + 1, bFrom: h.bFrom + k, bTo: h.bFrom + k + 1 });
    } else out.push(h);
  }
  return out;
}

/**
 * How to bring their changes into mine. `edits` are against `mine`, last first, so they can be
 * applied one after another without shifting the ones still to do.
 */
export function mergePlan<T>(base: T[], theirs: T[], mine: T[], same: (x: T, y: T) => boolean, rule: ConflictRule = "mine"): MergePlan<T> {
  const at = matches(base, mine, same);
  const before = (k: number) => {
    for (let i = k - 1; i >= 0; i--) if (at[i] >= 0) return at[i] + 1;
    return 0;
  };
  const after = (k: number) => {
    for (let i = k; i < base.length; i++) if (at[i] >= 0) return at[i];
    return mine.length;
  };
  const edits: Edit<T>[] = [];
  let conflicts = 0;
  for (const h of pairUp(diff(base, theirs, same))) {
    const items = theirs.slice(h.bFrom, h.bTo);
    if (h.aFrom === h.aTo) {
      edits.push({ from: before(h.aFrom), to: before(h.aFrom), items });
      continue;
    }
    let clean = true;
    for (let k = h.aFrom; k < h.aTo && clean; k++) {
      if (at[k] < 0 || (k > h.aFrom && at[k] !== at[k - 1] + 1)) clean = false;
    }
    if (clean) {
      edits.push({ from: at[h.aFrom], to: at[h.aTo - 1] + 1, items });
      continue;
    }
    conflicts++;
    if (rule === "theirs") edits.push({ from: before(h.aFrom), to: after(h.aTo), items });
  }
  edits.sort((x, y) => y.from - x.from || y.to - x.to);
  const kept: Edit<T>[] = [];
  let limit = Infinity;
  for (const e of edits) {
    if (e.to > limit) {
      conflicts++;
      continue;
    }
    kept.push(e);
    limit = e.from;
  }
  return { edits: kept, conflicts };
}

/** Apply a plan to a plain array (for lists that aren't in an editor). */
export function applyPlan<T>(mine: T[], plan: MergePlan<T>): T[] {
  const out = mine.slice();
  for (const e of plan.edits) out.splice(e.from, e.to - e.from, ...e.items);
  return out;
}
