import time

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from amy_common.identity import Actor, sign_token
from amy_common.people import People
from amy_common.sharing import Sharing, actor_of

SECRET = "s3cret"  # noqa: S105 - a test secret


def make(tmp_path):
    people = People(tmp_path / "a.db", SECRET, "sheets", "Sheets", "shs_")
    sharing = Sharing(people, "workbook", "workbook", param="wb_id")
    docs = {"old": "From before accounts"}
    sharing.adopt(list(docs))

    def auth(request: Request) -> None:
        token = request.headers.get("authorization", "")[7:]
        if token != "main-key":  # noqa: S105
            request.state.actor = people.actor(token)
            assert request.state.actor is not None

    r = APIRouter(prefix="/api", dependencies=[Depends(auth), Depends(sharing.guard())])

    @r.get("/workbooks")
    async def listing(request: Request) -> list[str]:
        seen = sharing.visible(actor_of(request))
        return sorted(d for d in docs if seen is None or d in seen)

    @r.post("/workbooks/{name}", status_code=201)
    async def create(request: Request, name: str) -> dict:
        docs[name] = name
        sharing.claim(name, actor_of(request))
        return {}

    @r.get("/workbooks/{wb_id}")
    async def read(wb_id: str) -> dict:
        return {"title": docs[wb_id]}

    @r.patch("/workbooks/{wb_id}")
    async def edit(wb_id: str) -> dict:
        return {}

    app = FastAPI()
    app.include_router(r)
    app.include_router(people.router())
    app.include_router(sharing.router(auth))
    c = TestClient(app)
    sessions = {}
    for i, (name, role) in enumerate([("alex", "admin"), ("sam", "member"), ("kim", "member")]):
        t = sign_token(SECRET, {"name": name, "role": role, "aud": "sheets", "jti": str(i),
                                "exp": time.time() + 60})  # fmt: skip
        sessions[name] = {
            "Authorization": "Bearer "
            + c.post("/api/auth/hub", json={"token": t}).json()["session"]
        }
    return c, sessions


def test_sharing(tmp_path, monkeypatch):
    c, s = make(tmp_path)
    # Before accounts: alex (first admin) owns it, everyone edits it.
    assert c.get("/api/shares/old", headers=s["alex"]).json()["role"] == "owner"
    assert c.patch("/api/workbooks/old", headers=s["sam"]).status_code == 200
    # New ones are private to whoever made them.
    assert c.post("/api/workbooks/plan", headers=s["sam"]).status_code == 201
    assert c.get("/api/workbooks", headers=s["kim"]).json() == ["old"]
    assert c.get("/api/workbooks/plan", headers=s["kim"]).status_code == 404
    assert c.get("/api/workbooks/plan", headers=s["alex"]).status_code == 404  # admins too
    assert c.get("/api/workbooks", headers={"Authorization": "Bearer main-key"}).json() == [
        "old",
        "plan",
    ]
    # Share as viewer: kim reads but can't change or reshare.
    r = c.put("/api/shares/plan", headers=s["sam"], json={"username": "kim", "role": "viewer"})
    assert r.status_code == 200 and r.json()["shares"][0]["username"] == "kim"
    assert c.get("/api/workbooks/plan", headers=s["kim"]).status_code == 200
    r = c.patch("/api/workbooks/plan", headers=s["kim"])
    assert r.status_code == 403 and "only view" in r.json()["detail"]
    assert (
        c.put(
            "/api/shares/plan", headers=s["kim"], json={"username": "alex", "role": "editor"}
        ).status_code
        == 403
    )
    assert (
        c.put(
            "/api/shares/plan", headers=s["sam"], json={"username": "sam", "role": "editor"}
        ).status_code
        == 400
    )
    # Give it away: sam keeps editing.
    assert (
        c.put("/api/shares/plan/owner", headers=s["sam"], json={"username": "kim"}).status_code
        == 200
    )
    v = c.get("/api/shares/plan", headers=s["sam"]).json()
    assert v["owner"] == "kim" and v["role"] == "editor" and not v["can_share"]
    assert c.get("/api/shares/plan", headers=s["kim"]).json()["role"] == "owner"
    assert (
        c.put("/api/shares/plan/owner", headers=s["kim"], json={"username": "nobody"}).status_code
        == 400
    )
    # The owner stops sharing the old one with everyone.
    assert c.delete("/api/shares/old?username=everyone", headers=s["alex"]).status_code == 200
    assert c.get("/api/workbooks/old", headers=s["sam"]).status_code == 404
    # A service account (a bot) is the service: it sees everything its scopes allow.
    request = type("R", (), {"state": type("S", (), {"actor": Actor("amy-bot", "bot")})()})()
    assert actor_of(request) is None
    assert [p["username"] for p in c.get("/api/people", headers=s["kim"]).json()] == [
        "alex",
        "kim",
        "sam",
    ]
