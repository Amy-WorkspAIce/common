export type Viewport = { width: number; height: number };

export type PwPage = {
  goto(url: string): Promise<unknown>;
  waitForTimeout(ms: number): Promise<void>;
  waitForFunction(fn: () => boolean, arg?: unknown, opts?: { timeout?: number }): Promise<unknown>;
  locator(selector: string): { first(): { waitFor(opts?: { timeout?: number; state?: string }): Promise<void> } };
  screenshot(opts: { path: string; fullPage?: boolean }): Promise<unknown>;
  evaluate<T>(fn: () => T): Promise<T>;
  on(event: "console", fn: (msg: { type(): string; text(): string }) => void): unknown;
  on(event: "pageerror", fn: (err: Error) => void): unknown;
};

export type PwTestInfo = { project: { name: string }; title: string };

export type PwTest = {
  (title: string, body: (args: { page: PwPage }, info: PwTestInfo) => Promise<void>): void;
  describe(title: string, body: () => void): void;
};

export type PwExpect = (value: unknown, message?: string) => {
  toBeLessThanOrEqual(n: number): void;
  toEqual(v: unknown): void;
};

export type Screen = {
  name: string;
  path: string;
  open?: (page: PwPage) => Promise<void>;
  phoneOnly?: boolean;
  desktopOnly?: boolean;
};

export const KEY = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env
  .AMY_KEY ?? "test-key";

export const SIZES: Record<string, Viewport> = {
  desktop: { width: 1280, height: 800 },
  "360": { width: 360, height: 740 },
  "390": { width: 390, height: 844 },
  "430": { width: 430, height: 932 },
  "390-landscape": { width: 844, height: 390 },
};

export const IGNORED_CONSOLE = [
  /Failed to load resource/i,
  /favicon/i,
  /\[vite\]/i,
  /Download the React DevTools/i,
  /ERR_ABORTED/i,
];

type Devices = Record<string, Record<string, unknown>>;

export function suiteProjects(devices: Devices, opts: { phones?: boolean; desktop?: boolean } = {}) {
  const { phones = true, desktop = true } = opts;
  const projects: { name: string; use: Record<string, unknown> }[] = [];
  if (desktop) {
    projects.push({ name: "desktop", use: { ...devices["Desktop Chrome"], viewport: SIZES.desktop } });
  }
  if (phones) {
    projects.push(
      { name: "360", use: { ...devices["Galaxy S9+"], viewport: SIZES["360"] } },
      { name: "390", use: { ...devices["iPhone 13"], defaultBrowserType: "chromium" } },
      { name: "430", use: { ...devices["iPhone 14 Pro Max"], defaultBrowserType: "chromium" } },
      {
        name: "390-landscape",
        use: { ...devices["iPhone 13 landscape"], defaultBrowserType: "chromium" },
      },
    );
  }
  return projects;
}

export function isPhone(info: PwTestInfo): boolean {
  return info.project.name !== "desktop";
}

export async function settle(page: PwPage, root = "#root > *") {
  await page.locator(root).first().waitFor({ timeout: 15_000 });
  await page
    .waitForFunction(() => !/Loading…|Loading\.\.\./.test(document.body.innerText), null, { timeout: 10_000 })
    .catch(() => {});
  await page.waitForTimeout(300);
}

export async function signIn(page: PwPage, key = KEY, root?: string) {
  await page.goto(`/#amy-key=${key}`);
  await settle(page, root);
}

export function watchConsole(page: PwPage, ignore: RegExp[] = []): string[] {
  const errors: string[] = [];
  const skip = [...IGNORED_CONSOLE, ...ignore];
  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    const text = msg.text();
    if (!skip.some((re) => re.test(text))) errors.push(text);
  });
  page.on("pageerror", (err) => {
    errors.push(String(err.message || err));
  });
  return errors;
}

export async function sideScroll(page: PwPage): Promise<number> {
  return page.evaluate(() => {
    const w = document.documentElement.clientWidth;
    return Math.max(document.documentElement.scrollWidth - w, document.body.scrollWidth - w);
  });
}

export function screenTests(
  test: PwTest,
  expect: PwExpect,
  screens: Screen[],
  opts: { root?: string; ignoreConsole?: RegExp[]; shots?: string } = {},
) {
  const shots = opts.shots ?? "e2e/screens";
  for (const s of screens) {
    test(`${s.name} opens cleanly and fits the screen`, async ({ page }, info) => {
      const phone = isPhone(info);
      if ((s.phoneOnly && !phone) || (s.desktopOnly && phone)) return;
      const errors = watchConsole(page, opts.ignoreConsole);
      await signIn(page, KEY, opts.root);
      await page.goto(s.path);
      await settle(page, opts.root);
      if (s.open) await s.open(page);
      await page.waitForTimeout(250);
      await page.screenshot({ path: `${shots}/${info.project.name}/${s.name}.png`, fullPage: true });
      expect(await sideScroll(page), "the page scrolls sideways").toBeLessThanOrEqual(1);
      expect(errors, "errors in the browser console").toEqual([]);
    });
  }
}

export function apiClient(url: string, key = KEY) {
  async function call<T = unknown>(method: string, path: string, body?: unknown): Promise<T> {
    const r = await fetch(url + path, {
      method,
      headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!r.ok) throw new Error(`${method} ${path}: ${r.status} ${await r.text()}`);
    return (r.status === 204 ? null : await r.json()) as T;
  }
  return call;
}

export async function waitHealthy(url: string, tries = 120) {
  for (let i = 0; i < tries; i++) {
    try {
      if ((await fetch(url + "/health")).ok) return;
    } catch {
      await new Promise((r) => setTimeout(r, 500));
      continue;
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`${url} never answered /health`);
}
