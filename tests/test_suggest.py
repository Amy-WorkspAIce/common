import asyncio
import json

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.identity import sign_token
from amy_common.people import People
from amy_common.suggest import PeopleSuggest

SECRET = "s3cret"  # noqa: S105


def _people(tmp_path, db: str = "a.db") -> People:
    people = People(tmp_path / db, SECRET, "docs", "Docs", "dcs_")
    for name in ("sam", "alma"):
        t = sign_token(SECRET, {"name": name, "aud": "docs", "jti": name, "exp": 9999999999})
        people.identity.sign_in(t)
    return people


class Hub:
    def __init__(self, people: list[dict] | None = None, status: int = 200):
        self.people = people or []
        self.status = status
        self.calls: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        q = request.url.params["q"]
        return httpx.Response(200, json={"people": [p for p in self.people if q in p["username"]]})


def _decode(token: str) -> dict:
    import base64

    payload = token.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def test_suggest_merges_the_hub_with_people_seen_here(tmp_path):
    hub = Hub([{"username": "al", "role": "admin"}, {"username": "alice", "role": "member"},
               {"username": "alma", "role": "member"}])  # fmt: skip
    s = PeopleSuggest(_people(tmp_path).identity, hub_url="http://hub:8480",
                      transport=httpx.MockTransport(hub.handle))  # fmt: skip
    out = asyncio.run(s.suggest("Al"))
    assert out["hub"] is True
    assert [p["username"] for p in out["people"]] == ["al", "alice", "alma"]
    assert out["people"][0]["role"] == "admin"
    claims = _decode(hub.calls[0].headers["Authorization"].removeprefix("Bearer "))
    assert claims == {**claims, "kind": "app-call", "iss": "docs", "aud": "hub"}
    asyncio.run(s.suggest("al"))
    assert len(hub.calls) == 1


def test_suggest_still_works_when_the_hub_is_down(tmp_path):
    hub = Hub(status=503)
    s = PeopleSuggest(_people(tmp_path).identity, hub_url="http://hub:8480",
                      transport=httpx.MockTransport(hub.handle))  # fmt: skip
    out = asyncio.run(s.suggest("a"))
    assert out["hub"] is False and [p["username"] for p in out["people"]] == ["alma", "sam"]
    no_hub = PeopleSuggest(_people(tmp_path, "b.db").identity, hub_url="")
    assert asyncio.run(no_hub.suggest("sa"))["people"][0]["username"] == "sam"


def test_suggest_adds_directory_names_and_photos(tmp_path):
    class Directory:
        async def lookup(self, names):
            return {"sam": {"name": "Sam Lee", "photo": "/p/sam.jpg"}} if "sam" in names else {}

    s = PeopleSuggest(_people(tmp_path).identity, Directory(), hub_url="")
    out = asyncio.run(s.suggest("s"))
    assert out["people"][0] == {"username": "sam", "role": "member", "name": "Sam Lee",
                                "photo": "/p/sam.jpg"}  # fmt: skip


def test_suggest_route_needs_the_apps_sign_in(tmp_path):
    from fastapi import HTTPException, Request

    def signed_in(request: Request) -> None:
        if request.headers.get("authorization") != "Bearer ok":
            raise HTTPException(401)

    app = FastAPI()
    app.include_router(PeopleSuggest(_people(tmp_path).identity, hub_url="").router(signed_in))
    c = TestClient(app)
    assert c.get("/api/people/suggest?q=s").status_code == 401
    r = c.get("/api/people/suggest?q=s", headers={"Authorization": "Bearer ok"})
    assert r.status_code == 200 and r.json()["people"][0]["username"] == "sam"
