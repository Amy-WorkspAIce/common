"""The MCP server's protocol handling, in a bare FastAPI app."""

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from amy_common.mcp import McpServer, McpTool, ToolFailed


async def echo(args: dict) -> str:
    return f"echo {args['text']}"


async def picky(args: dict) -> str:
    raise ToolFailed("Give a smaller number.")


async def broken(args: dict) -> str:
    raise RuntimeError("secret detail")


def make() -> TestClient:
    server = McpServer(
        "Docs",
        "1.2.3",
        "Use these tools for documents.",
        [
            McpTool(
                "echo",
                "Echo",
                "Says it back",
                echo,
                {"text": {"type": "string"}},
                ["text"],
                read_only=True,
            ),  # fmt: skip
            McpTool("picky", "Picky", "Refuses", picky),
            McpTool("broken", "Broken", "Fails", broken, destructive=True),
        ],
    )
    app = FastAPI()

    @app.post("/mcp")
    async def mcp(request: Request):
        return await server.handle(request)

    return TestClient(app)


def rpc(client: TestClient, method: str, params: dict | None = None, **kw):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, **kw)


def test_initialize_and_list():
    c = make()
    init = rpc(c, "initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["serverInfo"] == {"name": "Docs", "version": "1.2.3"}
    assert init["instructions"].startswith("Use these")
    unknown = rpc(c, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
    assert unknown["protocolVersion"] == "2025-11-25"
    tools = {t["name"]: t for t in rpc(c, "tools/list").json()["result"]["tools"]}
    assert tools["echo"]["annotations"]["readOnlyHint"] is True
    assert tools["echo"]["inputSchema"]["required"] == ["text"]
    assert tools["broken"]["annotations"]["destructiveHint"] is True
    assert rpc(c, "ping").json()["result"] == {}
    assert rpc(c, "nope").json()["error"]["code"] == -32601


def test_calls_and_errors():
    c = make()

    def call(name: str, args: dict | None = None) -> dict:
        return rpc(c, "tools/call", {"name": name, "arguments": args or {}}).json()["result"]

    assert call("echo", {"text": "hi"}) == {
        "content": [{"type": "text", "text": "echo hi"}],
        "isError": False,
    }
    missing = call("echo")
    assert missing["isError"] and "Missing: text" in missing["content"][0]["text"]
    assert call("picky")["content"][0]["text"] == "Give a smaller number."
    failed = call("broken")
    assert failed["isError"]
    assert failed["content"][0]["text"] == "Something went wrong in Docs; try again."
    assert call("nothing")["isError"]


def test_transport_rules():
    c = make()
    note = c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert note.status_code == 202
    assert c.post("/mcp", content=b"{not json").status_code == 400
    evil = rpc(c, "ping", headers={"Origin": "http://evil.example"})
    assert evil.status_code == 403
    same = rpc(c, "ping", headers={"Origin": "http://testserver"})
    assert same.status_code == 200
    batch = c.post("/mcp", json=[{"jsonrpc": "2.0", "id": 7, "method": "ping"}])
    assert batch.json() == [{"jsonrpc": "2.0", "id": 7, "result": {}}]
    bad = c.post("/mcp", json={"id": 1, "method": "ping"}).json()
    assert bad["error"]["code"] == -32600
