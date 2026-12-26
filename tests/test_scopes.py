from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from amy_common.identity import Identity
from amy_common.scopes import NEVER, PUBLIC, Scope, ScopeMap, area

scopes, rules = area("tasks", "/api/tasks", "/api/tasks/*", label="Tasks")
SCOPES = ScopeMap(
    [*scopes, Scope("status:read", "Read status")],
    [("* /api/keys*", NEVER), ("GET /health", PUBLIC), ("GET /api/status", "status:read"), *rules],
)


def make_app(bot_scopes):
    def auth(request: Request):
        request.state.scopes = bot_scopes
        SCOPES.check(request)

    app = FastAPI(dependencies=[Depends(auth)])
    for path in ("/api/tasks", "/api/tasks/{ref}", "/api/keys", "/api/status", "/health"):
        app.get(path)(lambda: {"ok": True})
    app.post("/api/tasks")(lambda: {"ok": True})
    return app


def test_scope_for_and_check():
    assert SCOPES.scope_for("GET", "/api/tasks/{ref}") == "tasks:read"
    assert SCOPES.scope_for("PATCH", "/api/tasks/{ref}") == "tasks:write"
    assert SCOPES.scope_for("DELETE", "/api/keys/{id}") == NEVER
    assert SCOPES.reads() == ["tasks:read", "status:read"]
    people = TestClient(make_app(None))
    assert people.post("/api/tasks").status_code == 200
    assert people.get("/api/keys").status_code == 200
    bot = TestClient(make_app(frozenset({"tasks:read"})))
    assert bot.get("/api/tasks/T-1").status_code == 200
    r = bot.post("/api/tasks")
    assert r.status_code == 403 and "tasks:write" in r.json()["detail"]
    assert bot.get("/api/keys").status_code == 403
    assert bot.get("/health").status_code == 200
    assert "status:read" in bot.get("/api/status").json()["detail"]


def test_uncovered_routes():
    app = make_app(None)
    app.get("/api/forgotten")(lambda: {})
    assert SCOPES.uncovered(app) == ["GET /api/forgotten"]


def test_unknown_scope_in_a_rule_is_an_error():
    import pytest

    with pytest.raises(ValueError):
        ScopeMap([], [("GET /api/x", "x:read")])


def test_keys_carry_their_scopes(tmp_path):
    import sqlite3
    from contextlib import contextmanager

    @contextmanager
    def connect():
        conn = sqlite3.connect(tmp_path / "x.db")
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    ident = Identity(connect, None, "x", "X", "xs_", "xk_")
    key, row = ident.create_service_key("ci", "alex")
    assert ident.service_key(key).scopes == frozenset()
    ident.set_scopes(row["id"], ["tasks:read"])
    assert ident.service_key(key).scopes == frozenset({"tasks:read"})
    assert ident.service_keys()[0]["scopes"] == ["tasks:read"]
    ident.revoke_service_key(row["id"])
    assert ident.scopes_of(row["id"]) is None


def test_mcp_tools_follow_scopes():
    import json

    from amy_common.mcp import McpServer, McpTool
    from amy_common.scopes import TOOLS

    smap = ScopeMap(
        scopes,
        [("POST /mcp", TOOLS)],
        tools=[("list_*", "tasks:read"), ("create_*", "tasks:write")],
    )

    async def run(args):
        return "done"

    tools = [McpTool("list_tasks", "", "", run), McpTool("create_task", "", "", run)]
    server = McpServer("X", "1", "", tools, scopes=smap)

    def make(bot_scopes):
        def auth(request: Request):
            request.state.scopes = bot_scopes
            smap.check(request)

        app = FastAPI(dependencies=[Depends(auth)])
        app.post("/mcp")(server.handle)
        return TestClient(app)

    def rpc(c, method, params):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return c.post("/mcp", content=json.dumps(body)).json()["result"]

    bot = make(frozenset({"tasks:read"}))
    assert [t["name"] for t in rpc(bot, "tools/list", {})["tools"]] == ["list_tasks"]
    out = rpc(bot, "tools/call", {"name": "create_task", "arguments": {}})
    assert out["isError"] and "tasks:write" in out["content"][0]["text"]
    assert rpc(bot, "tools/call", {"name": "list_tasks", "arguments": {}})["isError"] is False
    person = make(None)
    assert len(rpc(person, "tools/list", {})["tools"]) == 2
    assert smap.uncovered_tools(["list_x", "delete_x"]) == ["delete_x"]


def test_amy_129_role_only_grants_get_least_privilege():
    smap = ScopeMap(
        [
            Scope("tasks:read", "Read"),
            Scope("tasks:write", "Write"),
            Scope("projects:admin", "Manage projects"),
        ],
        [],
    )
    assert smap.for_role("viewer") == ["tasks:read"]
    assert smap.for_role(None) == ["tasks:read"]
    assert smap.for_role("editor") == ["tasks:read", "tasks:write"]
    assert [s["admin"] for s in smap.manifest()] == [False, False, True]


def test_amy_129_a_grant_without_scopes_may_do_nothing():
    from amy_common.scopes import OLD_GRANT

    bot = TestClient(make_app(frozenset({OLD_GRANT, "tasks:read"})))
    r = bot.get("/api/tasks")
    assert r.status_code == 403 and "Admin Dashboard" in r.json()["detail"]
    assert SCOPES.tool_refusal(frozenset({OLD_GRANT}), "list_tasks").startswith("This service")


def test_amy_249_making_a_granted_item_needs_write_or_admin():
    import pytest

    from amy_common.scopes import granted

    rule = granted("projects:admin", "tasks:write")
    m = ScopeMap(
        [*scopes, Scope("projects:admin", "Manage projects")],
        [("POST /api/projects", rule), ("* /api/projects*", "projects:admin")],
        tools=[("create_project", rule)],
    )
    assert m.scope_for("POST", "/api/projects") == rule
    assert m.tool_refusal(frozenset({"tasks:write"}), "create_project") is None
    assert m.tool_refusal(frozenset({"projects:admin"}), "create_project") is None
    why = m.tool_refusal(frozenset({"tasks:read"}), "create_project")
    assert why and "tasks:write" in why
    with pytest.raises(ValueError):
        ScopeMap([*scopes], [("POST /api/projects", granted("nope:admin", "tasks:write"))])

    def auth(request: Request):
        request.state.scopes = frozenset({"tasks:write"})
        m.check(request)

    app = FastAPI(dependencies=[Depends(auth)])
    app.post("/api/projects")(lambda: {"ok": True})
    app.patch("/api/projects/{ref}")(lambda: {"ok": True})
    bot = TestClient(app)
    assert bot.post("/api/projects").status_code == 200
    assert "projects:admin" in bot.patch("/api/projects/GGN").json()["detail"]
