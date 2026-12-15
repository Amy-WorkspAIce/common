import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.identity import sign_token
from amy_common.people import People

SECRET = "s3cret"  # noqa: S105 - a test secret


def test_people(tmp_path):
    people = People(tmp_path / "a.db", SECRET, "sheets", "Sheets", "shs_")
    app = FastAPI()
    app.include_router(people.router())
    c = TestClient(app)
    now = time.time()
    t = sign_token(SECRET, {"name": "sam", "role": "member", "aud": "sheets", "jti": "1",
                            "exp": now + 60})  # fmt: skip
    r = c.post("/api/auth/hub", json={"token": t})
    assert r.status_code == 200 and r.json()["user"]["username"] == "sam"
    assert people.actor(r.json()["session"]).username == "sam"
    assert c.post("/api/auth/hub", json={"token": t}).status_code == 401  # once
    access = sign_token(SECRET, {"kind": "access", "name": "kim", "aud": "sheets",
                                 "iat": int(now), "exp": int(now) + 300})  # fmt: skip
    assert people.actor(access).username == "kim"
    assert people.actor("amy_x") is None and people.actor("nonsense") is None
    no_secret = People(tmp_path / "b.db", None, "sheets", "Sheets", "shs_")
    assert no_secret.actor(access) is None
