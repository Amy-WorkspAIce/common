"""The search API an app serves so Home's one search box can find its things (AMY-198).
Declared in the manifest as ``"search": "/api/search"``, next to ``"files"``.

    GET /api/search?q=&limit=20  -> {"app", "items": [...]}

An item: ``{"id", "title", "kind", "snippet", "when", "open"}``:
- ``kind``: what it is, in one word (task, contact, event, entry, note...), for the result's icon;
- ``snippet``: a short line that shows why it matched, or what it is ("Due Fri", "Acme, CTO");
- ``when``: an ISO date or date-time the item is about (an event's start, a task's due date), or
  null;
- ``open``: where it opens, relative to the app ("/c/3f2a", "/?task=WEB-12");
- ``image`` (optional): a picture of it, as a path on the same app ("/api/contacts/3f2a/face")
  that Home loads as the person and shows next to the result (a person's photo or face), or "".

Each app answers only with what the request's person may see, as it would in the app itself.
Files are not searched here: Home already searches every app's files through ``/api/files``.
"""

import re
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends

MAX_RESULTS = 50
FIELDS = ("id", "title", "kind", "snippet", "when", "open", "image")
IMAGE = re.compile(r"^/api/[A-Za-z0-9/_.-]{1,200}$")


def search_item(raw: dict) -> dict:
    """One result in the shared shape: known fields only, text trimmed."""
    out = {k: raw.get(k) for k in FIELDS}
    out["id"] = "" if out["id"] is None else str(out["id"])
    out["title"] = str(out["title"] or "")[:300]
    out["kind"] = str(out["kind"] or "item")[:30]
    out["snippet"] = str(out["snippet"] or "")[:300]
    out["open"] = str(out["open"] or "/")
    image = str(out["image"] or "")
    out["image"] = image if IMAGE.match(image) and ".." not in image else ""
    return out


def search_router(app: str, find: Callable[[str, int], Awaitable[list[dict]] | list[dict]],
                  dependency: Callable, prefix: str = "/api/search") -> APIRouter:  # fmt: skip
    """Mount ``find(q, limit)``, which returns items in the app's own best-first order."""
    r = APIRouter(prefix=prefix, dependencies=[Depends(dependency)])

    @r.get("")
    async def search(q: str = "", limit: int = 20) -> dict:
        """What matches the words, as the person asking would see it in the app."""
        q = q.strip()[:200]
        limit = max(1, min(limit, MAX_RESULTS))
        if not q:
            return {"app": app, "items": []}
        found = find(q, limit)
        if hasattr(found, "__await__"):
            found = await found
        return {"app": app, "items": [search_item(i) for i in found][:limit]}

    return r
