import asyncio

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.directory import DirectoryPeople


class FakeDirectory:
    def __init__(self, people: dict, fail: bool = False):
        self.people = people
        self.fail = fail
        self.calls: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(dict(request.url.params) | {"auth": request.headers["authorization"]})
        if self.fail:
            return httpx.Response(503)
        names = request.url.params["u"].split(",")
        return httpx.Response(
            200, json={"people": {n: self.people[n] for n in names if n in self.people}}
        )


@pytest.fixture
def fake(monkeypatch):
    fake = FakeDirectory({"kim": {"username": "kim", "name": "Kim Park", "photo": "", "card": "c1",
                                  "title": "Designer"}})  # fmt: skip
    real = httpx.AsyncClient

    def client(*args, **kw):
        return real(transport=httpx.MockTransport(fake.handler), **kw)

    monkeypatch.setattr("amy_common.directory.httpx.AsyncClient", client)
    return fake


def test_lookup_asks_once_for_public_cards_and_caches(fake):
    people = DirectoryPeople("http://directory:8000/", "key")
    got = asyncio.run(people.lookup(["Kim", "jo", "kim"]))
    assert got == {"kim": fake.people["kim"]}
    assert fake.calls == [{"u": "kim,jo", "public": "1", "auth": "Bearer key"}]
    assert asyncio.run(people.lookup(["kim", "jo"])) == {"kim": fake.people["kim"]}
    assert len(fake.calls) == 1


def test_without_directory_or_when_it_is_down_lookups_are_empty(fake):
    assert asyncio.run(DirectoryPeople(None, None).lookup(["kim"])) == {}
    fake.fail = True
    assert asyncio.run(DirectoryPeople("http://directory:8000", "key").lookup(["kim"])) == {}


def test_router_serves_people_behind_the_apps_auth(fake):
    seen = []

    def auth():
        seen.append(True)

    app = FastAPI()
    app.include_router(DirectoryPeople("http://directory:8000", "key").router(auth))
    r = TestClient(app).get("/api/people/cards?u=kim,ghost")
    assert r.status_code == 200
    assert r.json() == {"available": True, "people": {"kim": fake.people["kim"]}}
    assert seen
