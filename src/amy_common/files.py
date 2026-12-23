"""The files API every document app serves (ADR-0017, AMY-73), so Home can show files from
all apps together. Declared in the manifest as ``"files": "/api/files"``.

    GET    /api/files?folder=&q=&recent=1&limit=50&sort=&dir=
                                                    -> {"app", "items": [...], "folders": [...]}
    PATCH  /api/files/{id}   {"name"?, "folder"?}     -> the item
    DELETE /api/files/{id}                            -> 204 (to the app's trash)
    GET    /api/files/{id}/text                       -> {"id", "name", "updated_at", "text"}

An item: ``{"id", "name", "kind", "folder", "path", "updated_at", "updated_by", "open"}``:
- ``kind``: doc, sheet, deck or note;
- ``folder``: a folder id, or null at the top;
- ``path``: the folders above it, for showing ("Engineering / Design");
- ``open``: where it opens, relative to the app ("/d/3f2a...").

A folder: ``{"id", "name", "parent", "path"}``. Apps without folders list none.

``sort`` (updated, name, kind or updated_by) and ``dir`` (asc or desc) order the whole list
before ``limit`` cuts it, so "A to Z" means A to Z of everything you can see, not of the newest
few. Without ``sort`` the source's own order is kept. Home merges the lists from every app with
the same ``sort_items``, so the order is the same across apps (AMY-189).

``text`` is the item's content as plain text or Markdown (a page, a sheet's cells as tab-separated
rows, a deck's slides), for Brain and search. Sources without a ``text`` method answer 404.

Each app writes a ``FileSource`` that answers only with what the request's person may see
(the app's own access rules, for the actor of the request), and mounts ``files_router``.
"""

import re
import unicodedata
from collections.abc import Callable
from typing import Protocol

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

KINDS = ("doc", "sheet", "deck", "note")
MAX_TEXT = 200_000
SORTS = ("updated", "name", "kind", "updated_by")
SCAN = 2000


def sort_items(items: list[dict], sort: str = "updated", direction: str = "") -> list[dict]:
    """Items in one order: newest first by default, other fields A to Z (case and accents
    ignored, numbers in number order), ties broken by name. Items missing the field go last."""
    if sort not in SORTS:
        raise FileError(f"Sort by one of: {', '.join(SORTS)}.")
    field = "updated_at" if sort == "updated" else sort
    descending = (direction or ("desc" if sort == "updated" else "asc")) == "desc"
    value = (lambda i: i[field]) if sort == "updated" else (lambda i: natural(i[field]))
    by_name = sorted(items, key=lambda i: natural(i.get("name") or ""))
    known = [i for i in by_name if i.get(field)]
    return sorted(known, key=value, reverse=descending) + [i for i in by_name if not i.get(field)]


def sort_rows(rows: list[dict], sort: str | None, direction: str | None = None,
              name: str = "title", kind: str | None = None) -> list[dict]:  # fmt: skip
    """An app's own list (workbooks, decks, pages, notes) in the files API's order, so the app's
    list, Amy's list tools and Home sort the same way (AMY-212). ``name`` is the row's title
    field; ``kind`` is the kind to sort by, if the rows have one. No ``sort`` keeps the order."""
    if not sort:
        return rows
    if direction not in (None, "", "asc", "desc"):
        raise FileError("Sort direction is asc or desc.")
    keyed = [{"name": r.get(name) or "", "updated_at": r.get("updated_at"),
              "updated_by": r.get("updated_by"), "kind": r.get(kind) if kind else None,
              "i": i} for i, r in enumerate(rows)]  # fmt: skip
    return [rows[k["i"]] for k in sort_items(keyed, sort, direction or "")]


def natural(text: str) -> tuple:
    """A sort key where "File 2" comes before "File 10", and case and accents don't matter."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c)
    ).casefold()
    return tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in re.split(r"(\d+)", plain.strip())
        if part
    )


class FileError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class FileSource(Protocol):
    app: str

    def items(self, folder: str | None, q: str, recent: bool, limit: int) -> list[dict]: ...

    def folders(self) -> list[dict]: ...

    def rename(self, item_id: str, name: str) -> dict: ...

    def move(self, item_id: str, folder: str | None) -> dict: ...

    def delete(self, item_id: str) -> None: ...


class TextSource(Protocol):
    def text(self, item_id: str) -> dict: ...


class FileChange(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    folder: str | None = Field(default=None, max_length=100)


def files_router(source: FileSource, dependency: Callable,
                 prefix: str = "/api/files") -> APIRouter:  # fmt: skip
    r = APIRouter(prefix=prefix, dependencies=[Depends(dependency)])

    def run(fn, *args):
        try:
            return fn(*args)
        except FileError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @r.get("")
    async def list_files(folder: str | None = None, q: str = "", recent: bool = False,
                         limit: int = 50, sort: str | None = None,
                         dir: str = "") -> dict:  # fmt: skip
        """What you can see: in one folder, matching words, or most recently changed, in the
        order asked for (``sort``, ``dir``)."""
        limit = max(1, min(limit, 200))
        if dir not in ("", "asc", "desc"):
            raise HTTPException(400, "dir is asc or desc.")
        if sort:
            if sort not in SORTS:
                raise HTTPException(400, f"Sort by one of: {', '.join(SORTS)}.")
            items = run(source.items, folder or None, q.strip()[:200], sort == "updated", SCAN)
            items = sort_items(items, sort, dir)
        else:
            items = run(source.items, folder or None, q.strip()[:200], recent, limit)
        return {"app": source.app, "items": items[:limit], "folders": run(source.folders),
                "sort": sort or None}  # fmt: skip

    @r.patch("/{item_id}")
    async def change_file(item_id: str, body: FileChange) -> dict:
        item = None
        if body.folder is not None:
            item = run(source.move, item_id, body.folder or None)
        if body.name is not None:
            item = run(source.rename, item_id, body.name.strip())
        if item is None:
            raise HTTPException(400, "Send a new name or folder.")
        return item

    @r.get("/{item_id}/text")
    async def file_text(item_id: str) -> dict:
        """The item's content as text, if you can see it."""
        reader = getattr(source, "text", None)
        if reader is None:
            raise HTTPException(404, f"{source.app} can't give files as text yet.")
        out = run(reader, item_id)
        return {"id": out["id"], "name": out["name"], "updated_at": out.get("updated_at"),
                "text": str(out.get("text") or "")[:MAX_TEXT]}  # fmt: skip

    @r.delete("/{item_id}", status_code=204)
    async def delete_file(item_id: str) -> Response:
        run(source.delete, item_id)
        return Response(status_code=204)

    return r


def matches(q: str, *texts: str | None) -> bool:
    """Every word of the search is in one of the texts (case ignored)."""
    words = q.lower().split()
    hay = " ".join(t or "" for t in texts).lower()
    return all(w in hay for w in words)
