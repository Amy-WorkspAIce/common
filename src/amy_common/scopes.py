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

NEVER = "!never"  # keys, tokens, accounts: never for a service account
PUBLIC = "!public"  # needs no key at all (health, sign-in); nothing to check
ANY = "!any"  # any key or session, no scope needed (a bot asking what it may do)
TOOLS = "!tools"  # the MCP endpoint: each tool call is checked by its own scope (``tools``)


@dataclass(frozen=True)
class Scope:
    id: str
    label: str
    description: str = ""

    @property
    def write(self) -> bool:
        return not self.id.endswith(":read")

    def manifest(self) -> dict:
        return {"id": self.id, "label": self.label, "description": self.description,
                "write": self.write}  # fmt: skip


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
            if scope not in self.scopes and scope != NEVER:
                raise ValueError(f"Tool rule {pattern!r} names an undeclared scope {scope!r}")
            self.tools.append((pattern, scope))
        for pattern, scope in rules:
            methods, _, path = pattern.partition(" ")
            if scope not in self.scopes and scope not in (NEVER, PUBLIC, ANY, TOOLS):
                raise ValueError(f"Rule {pattern!r} names an undeclared scope {scope!r}")
            allowed = None if methods == "*" else {m.strip().upper() for m in methods.split(",")}
            self.rules.append((allowed, path, scope))

    # -- the declared scopes --

    def ids(self) -> list[str]:
        return list(self.scopes)

    def reads(self) -> list[str]:
        return [s for s, v in self.scopes.items() if not v.write]

    def manifest(self) -> list[dict]:
        return [s.manifest() for s in self.scopes.values()]

    def known(self, wanted: Iterable[str]) -> tuple[list[str], list[str]]:
        """(scopes this app has, ones it doesn't know), from a list the hub sent."""
        have, unknown = [], []
        for s in wanted:
            (have if s in self.scopes else unknown).append(s)
        return have, unknown

    # -- routes --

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
        route = request.scope.get("route")
        path = getattr(route, "path", None) or request.url.path
        need = self.scope_for(request.method, path)
        if need in (PUBLIC, ANY, TOOLS):
            return
        if need is None or need == NEVER:
            raise HTTPException(403, "Service accounts can't use this.")
        if need not in scopes:
            raise HTTPException(403, self._needs(need))

    def _needs(self, need: str) -> str:
        label = self.scopes[need].label
        return (f"This service account needs the {need} scope ({label}). Ask an admin to add "
                "it in the hub (Settings, Service accounts).")  # fmt: skip

    # -- MCP tools --

    def tool_scope(self, name: str) -> str | None:
        for pattern, scope in self.tools:
            if fnmatch.fnmatchcase(name, pattern):
                return scope
        return None

    def tool_refusal(self, scopes: frozenset[str] | set[str] | None, name: str) -> str | None:
        """Why a service account can't call this tool, or None if it can."""
        if scopes is None:
            return None
        need = self.tool_scope(name)
        if need is None or need == NEVER:
            return "Service accounts can't use this tool."
        return None if need in scopes else self._needs(need)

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
