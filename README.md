# amy-common

Code the [Amy-WorkspAIce](https://github.com/Amy-WorkspAIce) apps share, so a fix lands once
instead of in every app's copy.

| Module | What it is | Used by |
|---|---|---|
| `amy_common.ai` | Client for the AI Platform's OpenAI-compatible API: lists chat models, streams replies as `("text" \| "reasoning", chunk)`, `complete()` for set jobs (asks reasoning models not to think, retries once with more room if they only think). Messages name the app (`AIClient(url, key, http, app="Docs")`). | Docs, Sheets, Slides, Tasks, Tavern |
| `amy_common.mcp` | A small MCP server: tools over the Streamable HTTP transport, single JSON responses, no sessions, cross-origin requests refused. The app checks its API key before handing the request over. | Docs, Sheets, Slides, Tasks |
| `amy_common.charts` | Charts drawn server-side as PNG (bar, horizontal/stacked bar, line, area, pie, scatter) in a colorblind-safe palette; refuses what wouldn't be readable, with advice. | Docs, Sheets, Slides |
| `amy_common.images` | Image uploads stored as files with random names; only real PNG/JPEG/GIF/WebP (checked by decoding), big ones scaled down, SVG refused, unused ones pruned. | Docs, Slides |
| `amy_common.directory` | `DirectoryPeople(url, key)`: names, small photos and roles for usernames from members' own Directory cards (public ones only), cached for five minutes; `.router(dep)` serves `GET /api/people/cards?u=` for `@amy-workspaice/suite/people`. Empty without Directory (v0.19). `.router(dep, identity=)` also serves the people suggestions below (v0.24). | Tasks, Docs, Brain |
| `amy_common.suggest` | `PeopleSuggest(identity, directory)`: name boxes that suggest people as you type (AMY-159, v0.24). Every hub account that can use the app (asked from the hub at `GET <AMY_HUB_URL>/api/people/directory`, signed with the app's hub secret, cached a minute) plus the people seen here, so it still works when the hub is down; names and photos from Directory. `.router(dep)` serves `GET /api/people/suggest?q=`; `Sharing` serves it too. | Docs, Sheets, Slides, Tasks, Calendar |
| `amy_common.dav` | Phone sync (AMY-200, AMY-217, v0.25): one CalDAV/CardDAV server for any app. The app gives a `DavBackend` (its collections, each item's etag, and get, put and delete of one item as iCalendar or vCard text); `dav_router(backend, DavStore(path), app_name, require, me)` serves `/dav/` (PROPFIND, REPORT multiget/query/sync-collection, GET, PUT, DELETE, If-Match/If-None-Match), `/.well-known/caldav` and `carddav`, and `GET/POST/DELETE /api/dav/passwords`. Sign-in is HTTP Basic with a per-person app password made in the app (shown once, stored hashed, ten wrong tries in ten minutes lock that name out); sync tokens and ctags come from the item etags, so a backend needs no change log. The client's own item names and UIDs are kept. Read-only collections refuse writes with 403. | Calendar, Directory |
| `amy_common.fetch` | `safe_fetch(url, http=, allow=, method=, ...)` (AMY-191, v0.27): fetch an address a person or a document supplied (calendar subscriptions, ntfy topics, links to attach, images to import, pages Amy reads) without reaching into the server's network. The name is resolved once, every address must be public (no loopback, private, link-local, `100.64.0.0/10` carrier-grade NAT where Tailscale lives, multicast or reserved; IPv4 inside IPv6 judged by the IPv4; 6to4 and Teredo refused), and the request connects to that exact address with the name kept in `Host` and as the TLS server name, so DNS rebinding can't swap in a private address. Each redirect is checked again (3 at most), 2 MB and 10 seconds by default, `truncate=True` to cut instead of fail, POSTs sent once. `allow_hosts("AMY_CALENDAR_ALLOW_HOSTS", ...)` reads the admin's `AMY_FETCH_ALLOW_HOSTS` (names with their subdomains, addresses, ranges like `192.168.50.0/24`, or `*`) plus an app's older setting. `FetchError` messages are fit to show. | Tasks, Calendar, Games, Directory, Docs, AI Platform |
| `amy_common.fake_ai` | A stand-in AI Platform for browser tests (AMY-238, v0.27): OpenAI-compatible `/v1/models` (`fake-chat` with tools, a speech and a transcription model), `/v1/chat/completions` (whole or streamed, tool calls), `/v1/audio/speech` (a silent WAV), `/v1/audio/transcriptions`, `/v1/embeddings`, with fixed answers from a JSON file (`{"answers": [{"match": regex, "reply" or "tool"}], "default", "transcript"}`). `GET /fake/requests` shows what the app asked. `python -m amy_common.fake_ai --port 8099 --answers e2e/fake-ai.json`. | Browser tests (`e2e.yml` `fake-ai`) |
| `amy_common.diagrams` | Mermaid diagram source checked before Amy's `add_diagram` tools save it (`check` refuses a source that names no diagram type, `fence` makes a ```` ```mermaid ```` block); the browser draws them (v0.15). | Docs, Slides |

## Frontend: `@amy-workspaice/suite` (v0.11, v0.12: `promptDialog` `secret`, v0.15.1: code and diagrams, v0.16: icons, v0.17: arrange, line and theme icons, v0.20: live updates shared across tabs, and merging, v0.21: `appLink`, v0.22.1: browser tests)

The same repo is also an npm package with the frontend code every app shares (AMY-135), as
TypeScript source that each app's Vite build compiles:

| Import | What it is |
|---|---|
| `@amy-workspaice/suite/theme` | The suite theme from the hub (`followSuiteTheme`, `useSuiteTheme`, `useFeature`, `SuiteThemeNote`). |
| `@amy-workspaice/suite/icons` | The one icon set every app uses (AMY-162): `<Icon name size label />` (outline, 1.5px stroke, currentColor; `label` makes it an image with a name, otherwise it's hidden from screen readers), `IconName`, `ICON_PATHS`. Add a new icon here, never in an app. |
| `@amy-workspaice/suite/dialog` | In-app dialogs instead of the browser's: `confirmDialog`, `promptDialog`, `alertDialog`; render `<DialogHost />` once in App. Brings its own CSS. |
| `@amy-workspaice/suite/drag` | Pointer-event drag and drop that works on phones (`useDrag`, `data-drop` targets). |
| `@amy-workspaice/suite/share` | The Share button and dialog for `amy_common.sharing` routes. |
| `@amy-workspaice/suite/code` | Code blocks (AMY-187): `highlight` (a small set of languages), `<CodeBlock code language>` for React renderers, `enhance(element)` for HTML already on the page, `languageOf`, `CODE_LANGUAGES`. A `mermaid` block is drawn as a diagram. Brings its own CSS. |
| `@amy-workspaice/suite/people` | People as every app shows them (AMY-197): `configurePeople(fetch)` once, then `<Person username />`, `<Avatar username />`, `usePerson`, `personName`. A username becomes the name and photo from the member's own Directory card and opens it (through Home when installed); without Directory it stays the username. `appLink(suite, app, path)` (v0.21) is where a page of another app opens, through Home when installed, so one app can link straight into another (Calendar opens a task in Tasks). Brings its own CSS. |
| `@amy-workspaice/suite/picker` | `<PersonPicker search value onChange onPick exclude>` (AMY-159, v0.25.1): a name box that lists matching people after one letter, with photo, name and an admin/bot tag; arrows, Enter and Esc; a misspelled name shows "No one called …" instead of submitting. `suggestFrom(api.raw)` asks the app's `/api/people/suggest`. The shared share dialog uses it. Styles in `people.css`. |
| `@amy-workspaice/suite/phonesync` | `<PhoneSync api appName onError>` (v0.25): Settings > Phone sync for apps on `amy_common.dav`: the server address and username, new app passwords (shown once), the list with Revoke, and set-up steps for iPhone, Mac, DAVx5 and Thunderbird (with the Use SSL note over plain HTTP). Import `phonesync.css`. |
| `@amy-workspaice/suite/diagram` | Mermaid diagrams, loaded only when a page has one: `<Diagram source>`, `drawInto(element, source)`, `renderDiagram`. A diagram that doesn't parse shows its source and the error. |
| `@amy-workspaice/suite/live` | Live updates that don't run the browser out of connections (AMY-136): `sharedStream(name, connect)` keeps one stream per browser for an app, opened by one tab (a Web Lock) and passed to the others over a BroadcastChannel; a tab coming into view takes over from a silent one. `eventStream(open)` reads server-sent events with fetch; `fingerprint(key)` tells accounts apart in the name. Browsers allow six connections per server across all tabs, so never open a stream per tab or per channel: subscribe to one stream and filter. |
| `@amy-workspaice/suite/merge` | Three-way merge of lists (AMY-28): `mergePlan(base, theirs, mine, same, rule)` brings someone else's change (Amy's edit, another tab's save) into what's open here without losing unsaved edits; a clash keeps `"mine"` or takes `"theirs"`. `applyPlan` for plain arrays. Use it instead of replacing what's on screen when a change arrives. |
| `@amy-workspaice/suite/testing` | Browser tests (AMY-201), for `frontend/e2e/` only, never the app: `suiteProjects(devices)` for `playwright.config.ts` (desktop 1280 and phones 360/390/430 plus landscape), `signIn(page)` with the test key, `settle(page)`, `watchConsole(page)` (errors that would fail a test), `sideScroll(page)`, `screenTests(test, expect, screens)` (every screen at every size: opens, no sideways scroll, no console errors, a screenshot), `apiClient(url)` and `waitHealthy(url)` for seed scripts. It takes `test` and `expect` from the app's own `@playwright/test`, so this package doesn't depend on Playwright. |

Apps pin a release in `frontend/package.json`, like the Python package:

```json
"@amy-workspaice/suite": "https://github.com/Amy-WorkspAIce/common/archive/refs/tags/v0.15.1.tar.gz"
```

CI type-checks it (`npx tsc -p .`) and runs the no-comments check.

### Browser tests in every app's CI

`.github/workflows/e2e.yml` is a reusable workflow: it installs the app, builds the frontend, starts the backend with a test key and a throwaway data folder, runs the seed script, then `npx playwright test` (Chromium only, cached), and uploads `frontend/e2e/screens/` as an artifact. An app's CI calls it:

```yaml
  browser:
    uses: Amy-WorkspAIce/common/.github/workflows/e2e.yml@v0.22.1
    with:
      app: docs
      port: 8500
```

Inputs: `seed` (default `e2e/seed.mjs`, empty for none), `env` (extra `NAME=value` lines for the app), `projects` (limit to some sizes), `fake-ai: true` (v0.27: starts `amy_common.fake_ai` on port 8099 and sets the app's `AMY_AI_URL` and `AMY_AI_KEY` to it; specs read `AMY_FAKE_AI_URL` to check what was asked) with `fake-ai-answers` (its answers file from the frontend folder). The app's pinned amy-common must be 0.27 or later for `fake-ai`. A new screen or flow ships with a spec in `frontend/e2e/`.

## Using it

Apps pin a release in `backend/pyproject.toml`; the tarball URL needs no git in the image:

```toml
dependencies = [
    "amy-common[charts,images] @ https://github.com/Amy-WorkspAIce/common/archive/refs/tags/v0.2.1.tar.gz",
]

[tool.hatch.metadata]
allow-direct-references = true
```

Extras: `charts` (matplotlib), `images` (Pillow). `ai`, `mcp` and `backup` need only httpx and FastAPI.

`backup` (v0.2): `backup_router(...)` gives an app `GET /api/backup` (a consistent `.tar.gz` of its data), `POST /api/backup/restore` (staged, applied by `apply_pending_restore()` at the next start) and `GET /api/export` (its content in open formats, no secrets), all under the app's own key. The hub uses them for backups (AMY-63). `sqlite_export(db)` (v0.2.1) adds every table as JSON to an export, without secret columns.

`identity` (v0.3): accounts for an app opened from the hub. `Identity(...)` exchanges the hub's one-time sign-in token for a session, keeps users, sessions, per-item shares (viewer or editor, or everyone signed in) and service keys (named bots with their own key, scoped to items, made in the app or pushed by the hub's service accounts). `actor_for(token, api_key)` says who a request is: the API key is the service (Amy, scripts). Docs and Tasks use it (ADR-0016). Since v0.4 a service key can also carry scopes (`set_scopes`), and its `Actor.scopes` says what it may do.

`scopes` (v0.4): what a service account may do, per area of an app (AMY-116). An app declares `Scope`s (`tasks:read`, `tasks:write`...) and a `ScopeMap` of rules from routes (`"GET /api/tasks*"`) and MCP tools (`"list_*"`) to scopes. Key, token and account routes map to `NEVER`. `check(request)` refuses a service account without the route's scope (403, naming the scope); `McpServer(..., scopes=)` lists and runs only the tools a bot's scopes allow. `uncovered(app)` and `uncovered_tools(names)` list anything without a scope, for a test that keeps every route covered. `manifest()` gives the list for the app's `amy-app.json` (`scopes`), which the hub shows as checkboxes.

`hub_accounts` (v0.5): hub service accounts for apps without accounts of their own (Sheets, Slides, Tavern). `HubAccounts(path, app_name, scopes)` keeps what the hub pushes (`PUT /api/service-accounts/hub/<id>` with a key hash and `grants.scopes`) in a database of its own, so exports never carry it; `authorize(request, token)` lets a key through with only its scopes; `router(dependency)` adds the hub's routes plus `GET /api/service-accounts/me` and `GET /api/scopes`. Add `HubAccounts.RULES` to the app's scope rules.

**Bots work for someone** (v0.13, AMY-182/183): the hub now sends each service account's `sponsor` (the admin who made or approved it). In apps with accounts, `Identity.set_bot_grant(name, keys, role, sponsor)` keeps the item keys a grant names, even before they exist; `bot_may_create(actor, key, noun)` refuses (403, naming the grant to add) a bot making a project or space its grant doesn't name; `share_bot_made(item_type, id, actor)` shares what a bot made with its sponsor as editor (the install's owner if none). For Sheets and Slides, `HubAccounts` keeps the sponsor and `Sharing.claim_made(id, actor)` (or `claim_request(id, request)`) does the same sharing; since v0.13.1 a hub service account is also the current actor, so MCP tools can tell it apart from the app key.

`files` (v0.6): the files API every document app serves for Home (ADR-0017): `files_router(source, dependency)` mounts `GET /api/files` (folder, search words, recent), `PATCH /api/files/{id}` (rename, move) and `DELETE /api/files/{id}`; the app's `FileSource` answers only with what the request's person may see. Also in v0.6, `Identity` accepts the hub's 5-minute **access tokens** (`kind: "access"`), so Home can call an app as the signed-in person. In v0.9, `GET /api/files/{id}/text` gives an item's content as text for sources with a `text(item_id)` method (Brain reads the other apps through it).

**Sort and search for Home** (v0.18, AMY-189/198): `GET /api/files` takes `sort` (updated, name, kind, updated_by) and `dir` (asc, desc) and orders everything the person can see before `limit` cuts it, so A to Z is right for big libraries; `sort_items(items, sort, dir)` is the same order, for merging lists from several apps. `search` is one search contract for everything that isn't a file: an app declares `"search": "/api/search"` in its manifest and mounts `search_router(app_name, find, dependency)`; `find(q, limit)` returns items shaped `{id, title, kind, snippet, when, open}` (`search_item` trims them), as the asking person may see them. Home's search box asks every app that declares it. Since v0.26 an item may also carry `image`: a path on the same app under `/api/` ("/api/contacts/3f2a/face") that Home loads as the person and shows beside the result, such as a person's photo or Immich face (AMY-241); anything else is dropped.

**My day cards for Home** (AMY-218/230): an app that has something for a person's day declares `"myday": "/api/my-day"` in its manifest (hub 0.27+ passes it to Home) and answers `GET /api/my-day` with `{"app", "cards": [{"id", "title", "items", "more", "open"}]}`. Items are search items (`{id, title, kind, snippet, when, open}`) plus a short `badge` ("Now", "−50%", "Tomorrow"); `more` counts what didn't fit; `open` is the app's page for the whole card. Send no card when there's nothing to show. Home shows every app's cards the same way, Calendar first; it adds the person's own Tasks, Brain's questions and recent files itself. Calendar (today's events, invitations to answer), Games (wishlist deals) and Directory (birthdays this week, with faces; v0.8, AMY-236) serve it. Items may carry `image` like search items.

**Forms for Home** (AMY-224, hub 0.30+): an app that takes requests through forms declares `"forms": "/api/forms/menu"` in its manifest and answers that `GET` with `{"app", "forms": [...]}`: the forms the asking person can fill in, as search items (`kind` "form", `snippet` saying what it's for and where it goes, `open` the form's page). Home shows them together in an "Ask for something" card. Tasks (0.39+) serves it.

`people` (v0.7): signing people in through the hub for apps without sharing yet (Sheets, Slides): `People(path, hub_secret, app_id, app_name, session_prefix)` stores sessions, `people.router()` adds `POST /api/auth/hub` and `POST /api/auth/sign-out`, and `people.actor(token)` is the person behind a session or an access token.

`sharing` (v0.8): owners and sharing for documents that stand alone (Sheets workbooks, Slides decks), with Docs' rules: `Sharing(people, kind, noun, param)`. A new document belongs to whoever made it (`claim`); the owner shares it as viewer or editor, or gives it away. `adopt(ids)` gives documents from before accounts to the install's owner, shared with everyone as editor. `Depends(sharing.guard())` on the app's router checks every route with the id in its path (viewer to read, editor otherwise); `visible(actor)` filters lists; `sharing.router(dep)` adds `GET /api/people` and `GET/PUT/DELETE /api/shares/{id}`, `PUT /api/shares/{id}/owner`. The app's key and service accounts are the service and see everything.

**No scopes means nothing** (v0.14, AMY-129): a service account may only do what its scopes list. A grant the hub sends without `scopes` (an Admin Dashboard from before scopes) is stored as `OLD_GRANT`, and every request and tool call from it gets a 403 telling the admin to update the Admin Dashboard; a service key with no scopes list may do nothing. `Scope.admin` (ids ending in `:admin`, e.g. `projects:admin`) is in the manifest, and `ScopeMap.for_role(role)` gives a role-only grant least privilege: a viewer reads, an editor reads and writes, never admin.

**A bot makes the one item its grant names** (v0.28, AMY-249): `granted(admin, write)` is a scope rule for making an app's container by key (`granted("projects:admin", "tasks:write")` on `POST /api/projects` and the `create_project` tool). A service account passes with either scope. The app then calls `bot_may_create(actor, key, noun, admin="projects:admin")`: without the admin scope, a bot may make only a key its hub grant names, and only if the grant makes it editor there. The app refuses a key that already exists before this, so nobody's item is taken over. `missing_note(name, key, noun, role, scopes, write)` is the sync note for a granted item that doesn't exist yet, saying whether the bot may make it or what it lacks.

## Changing it

1. Change it here, with tests (`pip install -e ".[dev]"`, then `ruff check .`, `ruff format --check .`, `pytest -q`).
2. Bump the version in `pyproject.toml` and `src/amy_common/__init__.py`, push, and tag `vX.Y.Z`.
3. Move each app's pin to the new tag and run its tests.

While working on both at once, install your checkout into the app's venv with
`pip install -e ../common` and pin the tag once it's released.

Keep it small: only code that two or more apps already use, with nothing app-specific
(pass names and wording in). Breaking changes bump the minor version while we're at 0.x.

## License

AGPL-3.0-or-later, like the apps.
