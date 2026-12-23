import pytest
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


def test_sort_items():
    from amy_common.files import sort_items

    items = [
        {"id": "1", "name": "file 10", "kind": "sheet", "updated_at": 5, "updated_by": "zoe"},
        {"id": "2", "name": "File 2", "kind": "doc", "updated_at": 9, "updated_by": None},
        {"id": "3", "name": "Émile", "kind": "deck", "updated_at": None, "updated_by": "amy"},
        {"id": "4", "name": "apple", "kind": "doc", "updated_at": 7, "updated_by": "amy"},
    ]
    ids = lambda got: [i["id"] for i in got]  # noqa: E731
    assert ids(sort_items(items)) == ["2", "4", "1", "3"]
    assert ids(sort_items(items, "updated", "asc")) == ["1", "4", "2", "3"]
    assert ids(sort_items(items, "name")) == ["4", "3", "2", "1"]
    assert ids(sort_items(items, "name", "desc")) == ["1", "2", "3", "4"]
    assert ids(sort_items(items, "kind")) == ["3", "4", "2", "1"]
    assert ids(sort_items(items, "updated_by")) == ["4", "3", "1", "2"]
    try:
        sort_items(items, "size")
    except FileError as exc:
        assert "Sort by" in str(exc)
    else:
        raise AssertionError("an unknown sort is refused")


class ManySource(Source):
    def __init__(self):
        super().__init__()
        self.asked = []
        self.data = {
            str(n): {"id": str(n), "name": f"Note {n:03d}", "kind": "note", "folder": None,
                     "path": "", "updated_at": 1000 - n, "updated_by": "sam", "open": f"/n/{n}"}
            for n in range(300)
        }  # fmt: skip

    def items(self, folder, q, recent, limit):
        self.asked.append(limit)
        return super().items(folder, q, recent, limit)[:limit]


def test_files_router_sorts_everything_before_the_limit():
    source = ManySource()
    app = FastAPI()
    app.include_router(files_router(source, lambda: None))
    c = TestClient(app)
    got = c.get("/api/files?sort=name&dir=desc&limit=3").json()
    assert [i["name"] for i in got["items"]] == ["Note 299", "Note 298", "Note 297"]
    assert got["sort"] == "name" and source.asked[-1] > 300
    got = c.get("/api/files?sort=updated&limit=2").json()
    assert [i["id"] for i in got["items"]] == ["0", "1"]
    assert c.get("/api/files?limit=2").json()["sort"] is None and source.asked[-1] == 2
    assert c.get("/api/files?sort=size").status_code == 400
    assert c.get("/api/files?sort=name&dir=up").status_code == 400


def test_sort_rows_orders_an_apps_own_list_like_the_files_api():
    from amy_common.files import FileError, sort_rows

    rows = [
        {"id": "a", "title": "Budget 10", "updated_at": 3.0, "updated_by": "kim"},
        {"id": "b", "title": "budget 2", "updated_at": 1.0, "updated_by": None},
        {"id": "c", "title": "Áction plan", "updated_at": 2.0, "updated_by": "amy"},
    ]
    assert sort_rows(rows, None) is rows
    assert [r["id"] for r in sort_rows(rows, "name")] == ["c", "b", "a"]
    assert [r["id"] for r in sort_rows(rows, "name", "desc")] == ["a", "b", "c"]
    assert [r["id"] for r in sort_rows(rows, "updated")] == ["a", "c", "b"]
    assert [r["id"] for r in sort_rows(rows, "updated_by")] == ["c", "a", "b"]
    with pytest.raises(FileError):
        sort_rows(rows, "colour")
    with pytest.raises(FileError):
        sort_rows(rows, "name", "sideways")
