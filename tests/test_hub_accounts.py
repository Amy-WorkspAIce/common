import hashlib
import hmac

from fastapi import Depends, FastAPI, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.testclient import TestClient

from amy_common.hub_accounts import HubAccounts
from amy_common.scopes import ScopeMap, area

scopes, rules = area("files", "/api/files", "/api/files/*")
SCOPES = ScopeMap(scopes, [*HubAccounts.RULES, *rules])
bearer = HTTPBearer(auto_error=False)


def make(tmp_path):
    accounts = HubAccounts(tmp_path / "service-accounts.db", "Sheets", SCOPES)

    def auth(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(bearer)):  # noqa: B008
        token = cred.credentials if cred else ""
        if token and hmac.compare_digest(token.encode(), b"main"):
            request.state.scopes = None
            return
        accounts.authorize(request, token)

    app = FastAPI()
    app.include_router(accounts.router(auth))
    app.get("/api/files", dependencies=[Depends(auth)])(lambda: [])
    app.post("/api/files", dependencies=[Depends(auth)])(lambda: {})
    return TestClient(app), accounts


def test_hub_accounts(tmp_path):
    c, accounts = make(tmp_path)
    main = {"Authorization": "Bearer main"}
    key = "amy_" + "x" * 40
    body = {"name": "Bot", "key_hash": hashlib.sha256(key.encode()).hexdigest(),
            "grants": {"scopes": ["files:read", "nope:write"]}}  # fmt: skip
    bot = {"Authorization": f"Bearer {key}"}
    assert c.get("/api/files", headers=bot).status_code == 401
    r = c.put("/api/service-accounts/hub/a1", json=body, headers=main)
    assert r.json()["notes"] == ["Sheets has no scope nope:write"]
    assert c.get("/api/files", headers=bot).status_code == 200
    r = c.post("/api/files", headers=bot)
    assert r.status_code == 403 and "files:write" in r.json()["detail"]
    assert c.put("/api/service-accounts/hub/a2", json=body, headers=bot).status_code == 403
    assert c.get("/api/service-accounts/me", headers=bot).json()["scopes"] == ["files:read"]
    assert c.get("/api/scopes", headers=bot).json()[0]["id"] == "files:read"
    body["grants"] = {}
    r = c.put("/api/service-accounts/hub/a1", json=body, headers=main)
    assert "update the Admin Dashboard" in r.json()["notes"][0]
    assert accounts.all()[0]["scopes"] == ["!old-grant"]
    r = c.get("/api/files", headers=bot)
    assert r.status_code == 403 and "AMY-129" in r.json()["detail"]
    assert c.delete("/api/service-accounts/hub/a1", headers=main).status_code == 204
    assert c.get("/api/files", headers=bot).status_code == 401
    assert SCOPES.uncovered(c.app) == []
