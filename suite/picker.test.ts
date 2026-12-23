import assert from "node:assert/strict";
import { test } from "node:test";
import { pickerKey, type KeyState } from "./pickerkeys.ts";

const people = [{ username: "alice" }, { username: "albert" }, { username: "alma" }];
const state = (over: Partial<KeyState> = {}): KeyState => ({ needle: "al", shown: people, open: true, active: 0, failed: false, ...over });

test("arrows move through the list and wrap", () => {
  assert.deepEqual(pickerKey("ArrowDown", state()), { prevent: true, open: true, active: 1 });
  assert.equal(pickerKey("ArrowDown", state({ active: 2 })).active, 0);
  assert.equal(pickerKey("ArrowUp", state({ active: 0 })).active, 2);
  assert.equal(pickerKey("ArrowDown", state({ shown: [] })).active, 0);
});

test("Enter picks the highlighted person instead of submitting", () => {
  assert.deepEqual(pickerKey("Enter", state({ active: 1 })), { prevent: true, pick: 1 });
});

test("Enter on an exact name picks it even with the list closed", () => {
  assert.deepEqual(pickerKey("Enter", state({ needle: "ALMA", open: false })), { prevent: true, pick: 2 });
});

test("Enter on a misspelled name says no one is called that", () => {
  const r = pickerKey("Enter", state({ needle: "alx", shown: [], open: false }));
  assert.deepEqual(r, { prevent: true, open: false, missing: "alx" });
});

test("when suggestions can't load, Enter submits what was typed", () => {
  assert.deepEqual(pickerKey("Enter", state({ needle: "kim", shown: [], open: false, failed: true })), { prevent: false });
});

test("Escape closes the list first, and only then reaches the dialog", () => {
  assert.deepEqual(pickerKey("Escape", state()), { prevent: true, stop: true, open: false });
  assert.deepEqual(pickerKey("Escape", state({ open: false })), { prevent: false });
});

test("other keys and an empty box do nothing special", () => {
  assert.deepEqual(pickerKey("a", state()), { prevent: false });
  assert.deepEqual(pickerKey("Enter", state({ needle: "" })), { prevent: false });
});
