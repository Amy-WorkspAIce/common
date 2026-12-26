"""Scopes for service accounts (AMY-116): what a bot may do, per area of an app.

Each app declares everything it can do as named scopes (``tasks:read``, ``models:write``...),
and maps every API route to one by method and path pattern. People (signed in, or the app's
main key) pass as before; a service account passes only with the route's scope. Routes for
keys, tokens and accounts map to ``NEVER``: no service account gets those.

    SCOPES = ScopeMap(
        [Scope("tasks:read", "Read tasks", "Projects, tasks, comments, sprints"), ...],
        [
            ("* /api/service-keys*", NEVER),
            ("GET /api/tasks*", "tasks:read"),
            ("* /api/tasks*", "tasks:write"),
            ("* /api/health", PUBLIC),
        ],
    )

The app's auth dependency sets ``request.state.scopes`` (None: not a service account, so no
limit) and calls ``SCOPES.check(request)``. Rules match the route's path template (as written
in the app, ``/api/tasks/{ref}``), first match wins. ``uncovered(app)`` lists the routes no
rule covers, for a test that keeps it that way.
"""

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass

from fastapi import HTTPException, Request

NEVER = "!never"
PUBLIC = "!public"
ANY = "!any"
TOOLS = "!tools"
GRANTED = "!granted|"
OLD_GRANT = "!old-grant"
OLD_GRANT_REFUSAL = (
    "This service account's grant came from an Admin Dashboard too old to send scopes, so it "
    "may do nothing here (AMY-129). Ask an admin to update the Admin Dashboard and check the "
    "account's scopes in Settings, Service accounts."
)


def granted(admin: str, write: str) -> str:
    """A rule for making one of the app's containers (a Tasks project, a Docs space) by key
    (AMY-249). A service account passes with ``admin``, or with ``write`` alone; the app then
    lets it make only an item its hub grant names, as editor (``Identity.bot_may_create``)."""
    return f"{GRANTED}{admin}|{write}"


def _granted(need: str | None) -> tuple[str, str] | None:
    if not need or not need.startswith(GRANTED):
        return None
    admin, _, write = need.removeprefix(GRANTED).partition("|")
    return admin, write


@dataclass(frozen=True)
class Scope:
    id: str
    label: str
    description: str = ""

    @property
    def write(self) -> bool:
        return not self.id.endswith(":read")

    @property
    def admin(self) -> bool:
        """Managing the app's containers, sharing or settings (``projects:admin``): never given
        by default, only ticked on purpose (AMY-129)."""
        return self.id.endswith(":admin")

    def manifest(self) -> dict:
        return {"id": self.id, "label": self.label, "description": self.description,
                "write": self.write, "admin": self.admin}  # fmt: skip


class ScopeMap:
    def __init__(self, scopes: Iterable[Scope], rules: Iterable[tuple[str, str]],
                 tools: Iterable[tuple[str, str]] = (),
                 prefixes: tuple[str, ...] = ("/api", "/v1", "/mcp")):  # fmt: skip
        """``rules``: ("METHODS /path-pattern", scope), first match wins. ``tools``: MCP tool
        name patterns and their scopes ("list_*", "tasks:read"), for the route mapped to
        ``TOOLS``."""
        self.scopes = {s.id: s for s in scopes}
        self.prefixes = prefixes
        self.rules: list[tuple[set[str] | None, str, str]] = []
        self.tools: list[tuple[str, str]] = []
        for pattern, scope in tools:
            self._declared(scope, f"Tool rule {pattern!r}", (NEVER,))
            self.tools.append((pattern, scope))
        for pattern, scope in rules:
            methods, _, path = pattern.partition(" ")
            self._declared(scope, f"Rule {pattern!r}", (NEVER, PUBLIC, ANY, TOOLS))
            allowed = None if methods == "*" else {m.strip().upper() for m in methods.split(",")}
            self.rules.append((allowed, path, scope))

    def _declared(self, scope: str, what: str, markers: tuple[str, ...]) -> None:
        pair = _granted(scope)
        for one in pair or (scope,):
            if one not in self.scopes and one not in markers:
                raise ValueError(f"{what} names an undeclared scope {one!r}")

    def ids(self) -> list[str]:
        return list(self.scopes)

    def _passes(self, need: str, scopes: frozenset[str] | set[str]) -> str | None:
        """Why these scopes don't meet ``need``, or None if they do."""
        pair = _granted(need)
        if pair is None:
            return None if need in scopes else self._needs(need)
        admin, write = pair
        if admin in scopes or write in scopes:
            return None
        return self._needs(write) + (f" ({admin} also works, but only {write} is needed to "
                                     "make what its grant names.)")  # fmt: skip

    def reads(self) -> list[str]:
        return [s for s, v in self.scopes.items() if not v.write]

    def for_role(self, role: str | None) -> list[str]:
        """Least privilege for a role-only grant (AMY-129): a viewer reads, an editor reads and
        writes; admin scopes are never included, an admin ticks them on purpose."""
        if role != "editor":
            return self.reads()
        return [s for s, v in self.scopes.items() if not v.admin]

    def manifest(self) -> list[dict]:
        return [s.manifest() for s in self.scopes.values()]

    def known(self, wanted: Iterable[str]) -> tuple[list[str], list[str]]:
        """(scopes this app has, ones it doesn't know), from a list the hub sent."""
        have, unknown = [], []
        for s in wanted:
            (have if s in self.scopes else unknown).append(s)
        return have, unknown

    def scope_for(self, method: str, path: str) -> str | None:
        """The scope a route needs (by its path template), or None if no rule covers it."""
        method = method.upper()
        for methods, pattern, scope in self.rules:
            if (
                methods is not None
                and method not in methods
                and not (method == "HEAD" and "GET" in methods)
            ):
                continue
            if fnmatch.fnmatchcase(path, pattern):
                return scope
        return None

    def check(self, request: Request) -> None:
        """Refuse a service account the route's scope doesn't allow (403, naming the scope)."""
        scopes = getattr(request.state, "scopes", None)
        if scopes is None:
            return
        if OLD_GRANT in scopes:
            raise HTTPException(403, OLD_GRANT_REFUSAL)
        route = request.scope.get("route")
        path = getattr(route, "path", None) or request.url.path
        need = self.scope_for(request.method, path)
        if need in (PUBLIC, ANY, TOOLS):
            return
        if need is None or need == NEVER:
            raise HTTPException(403, "Service accounts can't use this.")
        if why := self._passes(need, scopes):
            raise HTTPException(403, why)

    def _needs(self, need: str) -> str:
        label = self.scopes[need].label
        return (f"This service account needs the {need} scope ({label}). Ask an admin to add "
                "it in the hub (Settings, Service accounts).")  # fmt: skip

    def tool_scope(self, name: str) -> str | None:
        for pattern, scope in self.tools:
            if fnmatch.fnmatchcase(name, pattern):
                return scope
        return None

    def tool_refusal(self, scopes: frozenset[str] | set[str] | None, name: str) -> str | None:
        """Why a service account can't call this tool, or None if it can."""
        if scopes is None:
            return None
        if OLD_GRANT in scopes:
            return OLD_GRANT_REFUSAL
        need = self.tool_scope(name)
        if need is None or need == NEVER:
            return "Service accounts can't use this tool."
        return self._passes(need, scopes)

    def uncovered_tools(self, names: Iterable[str]) -> list[str]:
        return [n for n in names if self.tool_scope(n) is None]

    def uncovered(self, app) -> list[str]:
        """API routes no rule covers: "METHOD /path" (for a test that fails on any)."""
        out = []
        for route in _routes(app.routes):
            path = getattr(route, "path", "")
            if not path.startswith(self.prefixes):
                continue
            for method in sorted(getattr(route, "methods", None) or {"GET"}):
                if method in ("HEAD", "OPTIONS"):
                    continue
                if self.scope_for(method, path) is None:
                    out.append(f"{method} {path}")
        return out


def area(name: str, *paths: str, label: str = "", read: str = "", write: str = "",
         ) -> tuple[list[Scope], list[tuple[str, str]]]:  # fmt: skip
    """The usual pair for one area: ``<name>:read`` for GETs, ``<name>:write`` for the rest.
    Returns (scopes, rules) to add to a ScopeMap."""
    label = label or name.capitalize()
    scopes = [Scope(f"{name}:read", f"Read {label.lower()}", read),
              Scope(f"{name}:write", f"Change {label.lower()}", write)]  # fmt: skip
    rules = [(f"GET {p}", f"{name}:read") for p in paths]
    rules += [(f"* {p}", f"{name}:write") for p in paths]
    return scopes, rules


def _routes(routes):
    """Every route, also inside included routers (FastAPI 0.165 keeps those as one entry)."""
    for route in routes:
        if hasattr(route, "effective_route_contexts"):
            yield from route.effective_route_contexts()
        else:
            yield route
