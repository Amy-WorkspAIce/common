import assert from "node:assert/strict";
import { test } from "node:test";
import { applyPlan, diff, matches, mergePlan } from "./merge.ts";

const same = (a: string, b: string) => a === b;
const merge = (base: string[], theirs: string[], mine: string[], rule: "mine" | "theirs" = "mine") => {
  const plan = mergePlan(base, theirs, mine, same, rule);
  return { out: applyPlan(mine, plan), conflicts: plan.conflicts };
};

test("diff finds the changed runs", () => {
  assert.deepEqual(diff(["a", "b", "c"], ["a", "x", "c"], same), [{ aFrom: 1, aTo: 2, bFrom: 1, bTo: 2 }]);
  assert.deepEqual(diff(["a", "b"], ["a", "b"], same), []);
  assert.deepEqual(matches(["a", "b", "c"], ["a", "c"], same), [0, -1, 1]);
});

test("typing that wasn't saved survives their edit elsewhere", () => {
  const base = ["Title", "One", "Two", "Three"];
  const theirs = ["Title", "One", "Two (Amy)", "Three"];
  const mine = ["Title", "One, typed just now", "Two", "Three"];
  assert.deepEqual(merge(base, theirs, mine), { out: ["Title", "One, typed just now", "Two (Amy)", "Three"], conflicts: 0 });
});

test("their insertions and deletions land in the right place", () => {
  const base = ["a", "b", "c", "d"];
  const theirs = ["a", "new", "b", "d"];
  const mine = ["a", "b", "mine", "c", "d", "end"];
  assert.deepEqual(merge(base, theirs, mine).out, ["a", "new", "b", "mine", "d", "end"]);
});

test("a whole rewrite of the same length only touches the items they changed", () => {
  const base = ["a", "b", "c"];
  const theirs = ["A", "b2", "C"];
  const mine = ["a", "b, mine", "c"];
  assert.deepEqual(merge(base, theirs, mine), { out: ["A", "b, mine", "C"], conflicts: 1 });
});

test("a clash keeps mine by default, or takes theirs when asked", () => {
  const base = ["a", "b", "c"];
  const theirs = ["a", "b (theirs)", "c"];
  const mine = ["a", "b (mine)", "c"];
  assert.deepEqual(merge(base, theirs, mine), { out: mine, conflicts: 1 });
  assert.deepEqual(merge(base, theirs, mine, "theirs"), { out: theirs, conflicts: 1 });
});

test("nothing of mine changed means I get theirs exactly", () => {
  const base = ["a", "b", "c", "d", "e"];
  const theirs = ["z", "b", "d", "x", "y", "e", "f"];
  assert.deepEqual(merge(base, theirs, base.slice()).out, theirs);
});

test("edits on both sides of the list don't disturb each other", () => {
  const base = ["1", "2", "3", "4", "5", "6"];
  const theirs = ["1", "2", "3", "4", "5", "6", "7"];
  const mine = ["0", "1", "2", "3", "4", "5", "6"];
  assert.deepEqual(merge(base, theirs, mine).out, ["0", "1", "2", "3", "4", "5", "6", "7"]);
  const empty = merge([], ["x"], ["y"]);
  assert.deepEqual(empty.out, ["x", "y"]);
});
