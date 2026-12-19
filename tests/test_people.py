import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.identity import sign_token
from amy_common.people import People

SECRET = "s3cret"  # noqa: S105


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
    assert c.post("/api/auth/hub", json={"token": t}).status_code == 401
    access = sign_token(SECRET, {"kind": "access", "name": "kim", "aud": "sheets",
                                 "iat": int(now), "exp": int(now) + 300})  # fmt: skip
    assert people.actor(access).username == "kim"
    assert people.actor("amy_x") is None and people.actor("nonsense") is None
    no_secret = People(tmp_path / "b.db", None, "sheets", "Sheets", "shs_")
    assert no_secret.actor(access) is None


def test_account_deleted_event_signs_the_person_out_and_tells_the_app(tmp_path):
    people = People(tmp_path / "a.db", SECRET, "sheets", "Sheets", "shs_")
    gone: list[str] = []
    app = FastAPI()
    app.include_router(people.router(on_deleted=gone.append))
    c = TestClient(app)
    now = time.time()
    signin = sign_token(SECRET, {"name": "sam", "aud": "sheets", "jti": "a", "exp": now + 60})
    session = c.post("/api/auth/hub", json={"token": signin}).json()["session"]
    assert people.actor(session).username == "sam"

    event = sign_token(SECRET, {"kind": "account-deleted", "name": "sam", "aud": "sheets",
                                "jti": "b", "exp": now + 60})  # fmt: skip
    r = c.post("/api/auth/hub/account-deleted", json={"token": event})
    assert r.status_code == 200 and r.json() == {"forgotten": "sam"}
    assert gone == ["sam"] and people.actor(session) is None
    assert c.post("/api/auth/hub/account-deleted", json={"token": event}).status_code == 401

    other_app = sign_token(SECRET, {"kind": "account-deleted", "name": "kim", "aud": "docs",
                                    "jti": "c", "exp": now + 60})  # fmt: skip
    assert c.post("/api/auth/hub/account-deleted", json={"token": other_app}).status_code == 401
    wrong_kind = sign_token(SECRET, {"name": "kim", "aud": "sheets", "jti": "d", "exp": now + 60})
    assert c.post("/api/auth/hub/account-deleted", json={"token": wrong_kind}).status_code == 401
    forged = sign_token("nope", {"kind": "account-deleted", "name": "kim", "aud": "sheets",
                                 "jti": "e", "exp": now + 60})  # fmt: skip
    assert c.post("/api/auth/hub/account-deleted", json={"token": forged}).status_code == 401
    assert gone == ["sam"]
