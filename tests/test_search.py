from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.search import search_item, search_router


def test_search_item_keeps_the_shared_shape():
    got = search_item({"id": 7, "title": "Ada", "kind": "contact", "secret": "x", "open": "/c/7"})
    assert got == {"id": "7", "title": "Ada", "kind": "contact", "snippet": "", "when": None,
                   "open": "/c/7", "image": ""}  # fmt: skip


def test_search_item_image_is_a_path_on_the_same_app():
    ok = search_item({"id": "a", "image": "/api/contacts/a/face"})
    assert ok["image"] == "/api/contacts/a/face"
    for bad in (
        "https://evil.example/x.png",
        "/api/../admin",
        "data:image/png;base64,AA",
        "/c/a",
        "/api/a?x=1",
        5,
    ):
        assert search_item({"id": "a", "image": bad})["image"] == ""


def test_search_router_sync_and_async():
    seen = []

    def find(q, limit):
        seen.append((q, limit))
        return [{"id": n, "title": f"{q} {n}", "kind": "task", "open": f"/t/{n}"} for n in range(9)]

    async def find_async(q, limit):
        return [{"id": "e1", "title": "Standup", "kind": "event", "when": "2026-12-22T09:00"}]

    app = FastAPI()
    app.include_router(search_router("Tasks", find, lambda: None))
    app.include_router(search_router("Calendar", find_async, lambda: None, prefix="/cal"))
    c = TestClient(app)
    got = c.get("/api/search?q=%20plan%20&limit=3").json()
    assert got["app"] == "Tasks" and [i["id"] for i in got["items"]] == ["0", "1", "2"]
    assert seen[-1] == ("plan", 3)
    assert c.get("/api/search?q=").json()["items"] == [] and len(seen) == 1
    assert c.get("/api/search?q=x&limit=999").json()["items"] and seen[-1][1] == 50
    assert c.get("/cal?q=stand").json()["items"][0]["when"] == "2026-12-22T09:00"
