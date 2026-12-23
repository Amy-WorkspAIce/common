import assert from "node:assert/strict";
import { test } from "node:test";
import { IGNORED_CONSOLE, apiClient, screenTests, suiteProjects } from "./testing.js";

test("suiteProjects gives desktop and four phone sizes", () => {
  const devices = new Proxy({}, { get: () => ({ userAgent: "x" }) });
  const names = suiteProjects(devices).map((p) => p.name);
  assert.deepEqual(names, ["desktop", "360", "390", "430", "390-landscape"]);
  assert.deepEqual(suiteProjects(devices, { desktop: false }).map((p) => p.name).length, 4);
});

test("screenTests registers one test per screen", () => {
  const titles = [];
  const fakeTest = (title) => titles.push(title);
  screenTests(fakeTest, () => ({}), [{ name: "home", path: "/" }, { name: "settings", path: "/settings" }]);
  assert.deepEqual(titles, ["home opens cleanly and fits the screen", "settings opens cleanly and fits the screen"]);
});

test("ordinary noise in the console is ignored", () => {
  assert.ok(IGNORED_CONSOLE.some((re) => re.test("Failed to load resource: the server responded with a status of 404")));
  assert.ok(!IGNORED_CONSOLE.some((re) => re.test("TypeError: x is undefined")));
});

test("apiClient sends the key and reads JSON", async () => {
  const seen = [];
  globalThis.fetch = async (url, init) => {
    seen.push([url, init.headers.Authorization]);
    return { ok: true, status: 200, json: async () => ({ ok: 1 }) };
  };
  const call = apiClient("http://x", "k");
  assert.deepEqual(await call("GET", "/api/me"), { ok: 1 });
  assert.deepEqual(seen, [["http://x/api/me", "Bearer k"]]);
});
