/** What a key does in ``<PersonPicker>`` (AMY-159), kept apart so it can be tested. */
export type KeyState = {
  needle: string;
  shown: { username: string }[];
  open: boolean;
  active: number;
  failed: boolean;
};

export type KeyResult = {
  prevent: boolean;
  stop?: boolean;
  open?: boolean;
  active?: number;
  pick?: number;
  missing?: string;
};

export function pickerKey(key: string, s: KeyState): KeyResult {
  const n = s.shown.length;
  if (key === "ArrowDown" || key === "ArrowUp") {
    const step = key === "ArrowDown" ? 1 : n - 1;
    return { prevent: true, open: true, active: n ? (s.active + step) % n : 0 };
  }
  if (key === "Escape") return s.open ? { prevent: true, stop: true, open: false } : { prevent: false };
  if (key !== "Enter" || !s.needle) return { prevent: false };
  if (s.open && s.shown[s.active]) return { prevent: true, pick: s.active };
  const exact = s.shown.findIndex((p) => p.username.toLowerCase() === s.needle.toLowerCase());
  if (exact >= 0) return { prevent: true, pick: exact };
  if (s.failed) return { prevent: false };
  return { prevent: true, open: false, missing: s.needle };
}
