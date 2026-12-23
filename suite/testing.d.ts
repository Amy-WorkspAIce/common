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

export declare const KEY: string;
export declare const SIZES: Record<string, Viewport>;
export declare const IGNORED_CONSOLE: RegExp[];
export declare function suiteProjects(
  devices: Record<string, Record<string, unknown>>,
  opts?: { phones?: boolean; desktop?: boolean },
): { name: string; use: Record<string, unknown> }[];
export declare function isPhone(info: PwTestInfo): boolean;
export declare function settle(page: PwPage, root?: string): Promise<void>;
export declare function signIn(page: PwPage, key?: string, root?: string): Promise<void>;
export declare function watchConsole(page: PwPage, ignore?: RegExp[]): string[];
export declare function sideScroll(page: PwPage): Promise<number>;
export declare function screenTests(
  test: PwTest,
  expect: PwExpect,
  screens: Screen[],
  opts?: { root?: string; ignoreConsole?: RegExp[]; shots?: string },
): void;
export declare function apiClient(
  url: string,
  key?: string,
): <T = unknown>(method: string, path: string, body?: unknown) => Promise<T>;
export declare function waitHealthy(url: string, tries?: number): Promise<void>;
