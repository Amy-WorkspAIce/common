from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.files import FileError, files_router, matches


class Source:
    app = "Test"

    def __init__(self):
        self.data = {"a": {"id": "a", "name": "Plan", "kind": "doc", "folder": None, "path": "",
                            "updated_at": 2, "updated_by": "sam", "open": "/d/a"},
                      "b": {"id": "b", "name": "Budget", "kind": "doc", "folder": "f", "path": "F",
                            "updated_at": 1, "updated_by": "sam", "open": "/d/b"}}  # fmt: skip

    def items(self, folder, q, recent, limit):
        out = [i for i in self.data.values() if (folder is None or i["folder"] == folder)
               and matches(q, i["name"])]  # fmt: skip
        return sorted(out, key=lambda i: -i["updated_at"]) if recent else out

    def folders(self):
        return [{"id": "f", "name": "F", "parent": None, "path": ""}]

    def rename(self, item_id, name):
        if item_id not in self.data:
            raise FileError("No such file.", 404)
        self.data[item_id]["name"] = name
        return self.data[item_id]

    def move(self, item_id, folder):
        self.data[item_id]["folder"] = folder
        return self.data[item_id]

    def delete(self, item_id):
        self.data.pop(item_id)


def test_files_router():
    app = FastAPI()
    app.include_router(files_router(Source(), lambda: None))
    c = TestClient(app)
    got = c.get("/api/files?recent=1").json()
    assert got["app"] == "Test" and [i["id"] for i in got["items"]] == ["a", "b"]
    assert [i["id"] for i in c.get("/api/files?q=bud").json()["items"]] == ["b"]
    assert [i["id"] for i in c.get("/api/files?folder=f").json()["items"]] == ["b"]
    assert c.patch("/api/files/a", json={"name": "Plan 2", "folder": "f"}).json()["folder"] == "f"
    assert c.patch("/api/files/zz", json={"name": "x"}).status_code == 404
    assert c.patch("/api/files/a", json={}).status_code == 400
    assert c.delete("/api/files/a").status_code == 204


class TextSource(Source):
    def text(self, item_id):
        if item_id not in self.data:
            raise FileError("No such file.", 404)
        return {**self.data[item_id], "text": "# Plan\n\nShip it."}


def test_file_text():
    app = FastAPI()
    app.include_router(files_router(TextSource(), lambda: None))
    c = TestClient(app)
    got = c.get("/api/files/a/text").json()
    assert got == {"id": "a", "name": "Plan", "updated_at": 2, "text": "# Plan\n\nShip it."}
    assert c.get("/api/files/zz/text").status_code == 404
    plain = FastAPI()
    plain.include_router(files_router(Source(), lambda: None))
    assert TestClient(plain).get("/api/files/a/text").status_code == 404
