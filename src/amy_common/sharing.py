"""Owners and sharing for apps whose documents stand alone (Sheets workbooks, Slides decks):
the same rules as Docs (ADR-0016), one document at a time (AMY-54).

- A document belongs to whoever made it. The owner shares it with people (or everyone signed
  in) as **viewer** (read) or **editor** (change, trash), gives it away, and empties it from
  the trash for good.
- Documents from before accounts, and ones made with the app's key (Amy, scripts), belong to
  the install's owner: the first admin who signs in. The ones from before accounts are also
  shared with everyone as editor, so turning accounts on hides nothing; the owner can stop that.
- The app's key and hub service accounts are the service: they see and change everything
  (service accounts within their scopes).

    sharing = Sharing(people, "workbook", "workbook", param="wb_id")
    sharing.adopt(db.all_ids())                    # once, at start
    router = APIRouter(dependencies=[Depends(require_api_key), Depends(sharing.guard())])
    app.include_router(sharing.router(require_api_key))
    # list: keep ids in sharing.visible(actor) (None means all); create: sharing.claim(id, actor)
"""

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from amy_common.identity import EVERYONE, RANK, AccessError, Actor
from amy_common.people import People
from amy_common.suggest import PeopleSuggest

SCHEMA = """
CREATE TABLE IF NOT EXISTS owners (
    item_type TEXT NOT NULL,
    item_id TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    PRIMARY KEY (item_type, item_id)
);
"""


def actor_of(request: Request) -> Actor | None:
    """The signed-in person, or None for the service (the app's key, a service account)."""
    actor = getattr(request.state, "actor", None)
    return None if actor is None or actor.service or actor.bot else actor


class Sharing:
    def __init__(self, people: People, kind: str, noun: str, param: str):
        self.people = people
        self.id = people.identity
        self.suggester = PeopleSuggest(self.id)
        self.kind = kind
        self.noun = noun
        self.param = param
        self.accounts = None
        with self.id.connect() as conn:
            conn.executescript(SCHEMA)

    def _row(self, item_id: str) -> dict | None:
        return self.id._one(
            "SELECT owner FROM owners WHERE item_type = ? AND item_id = ?", (self.kind, item_id)
        )

    def owner_of(self, item_id: str) -> str | None:
        row = self._row(item_id)
        return (row["owner"] if row else "") or self.id.owner()

    def adopt(self, ids: list[str]) -> int:
        """Give documents without an owner to the install's owner, shared with everyone as
        editor (the documents from before accounts). Returns how many."""
        n = 0
        now = time.time()
        with self.id.connect() as conn:
            for item_id in ids:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO owners VALUES (?, ?, '', ?)", (self.kind, item_id, now)
                )
                if cur.rowcount:
                    n += 1
                    conn.execute(
                        "INSERT OR IGNORE INTO shares VALUES (?, ?, ?, 'editor', ?, '')",
                        (self.kind, item_id, EVERYONE, now),
                    )
        return n

    def claim(self, item_id: str, actor: Actor | None) -> None:
        """A new document belongs to the person who made it (the install's owner for the
        service)."""
        owner = actor.username if actor and not actor.service else ""
        with self.id.connect() as conn:
            conn.execute(
                "INSERT INTO owners VALUES (?, ?, ?, ?) ON CONFLICT(item_type, item_id) "
                "DO UPDATE SET owner = excluded.owner",
                (self.kind, item_id, owner, time.time()),
            )

    def claim_request(self, item_id: str, request: Request) -> str | None:
        """``claim_made`` for whoever made the request."""
        if self.accounts is None:
            self.accounts = getattr(request.app.state, "hub_accounts", None)
        return self.claim_made(item_id, getattr(request.state, "actor", None))

    def claim_made(self, item_id: str, actor: Actor | None) -> str | None:
        """``claim`` a new document; what a hub service account makes is also shared with the
        person it works for (its sponsor, from ``self.accounts``), as editor (AMY-183). Returns
        who that was (the install's owner already sees what the service makes), else None."""
        bot = actor is not None and actor.bot
        self.claim(item_id, None if bot or (actor and actor.service) else actor)
        if not bot:
            return None
        owner = self.id.owner()
        found = self.accounts.sponsor_of(actor.username) if self.accounts is not None else None
        sponsor = found or owner
        if sponsor and not self.id.same(sponsor, owner):
            self.id.set_share(self.kind, item_id, sponsor, "editor", by=actor.username,
                              owner=owner)  # fmt: skip
        return sponsor

    def forget(self, item_id: str) -> None:
        """The document is gone for good."""
        with self.id.connect() as conn:
            conn.execute(
                "DELETE FROM owners WHERE item_type = ? AND item_id = ?", (self.kind, item_id)
            )
        self.id.forget_item(self.kind, item_id)

    def give(self, item_id: str, username: str, actor: Actor | None) -> str:
        """Give a document to someone else; the old owner keeps editor access."""
        self.require(item_id, actor, "owner")
        to = self.id.user((username or "").strip().lstrip("@"))
        if to is None or to.bot:
            raise AccessError("Give it to someone who has opened this app before.", 400)
        old = self.owner_of(item_id)
        with self.id.connect() as conn:
            conn.execute(
                "INSERT INTO owners VALUES (?, ?, ?, ?) ON CONFLICT(item_type, item_id) "
                "DO UPDATE SET owner = excluded.owner",
                (self.kind, item_id, to.username, time.time()),
            )
            conn.execute(
                "DELETE FROM shares WHERE item_type = ? AND item_id = ? AND username = ?",
                (self.kind, item_id, to.username),
            )
        if old and not self.id.same(old, to.username):
            self.id.set_share(self.kind, item_id, old, "editor", by=self._by(actor),
                              owner=to.username)  # fmt: skip
        return to.username

    def role(self, item_id: str, actor: Actor | None) -> str | None:
        """owner, editor, viewer or None."""
        if actor is None or actor.service:
            return "owner"
        if self.id.same(self.owner_of(item_id), actor.username):
            return "owner"
        return self.id.shared_role(self.kind, item_id, actor.username)

    def visible(self, actor: Actor | None) -> dict[str, str] | None:
        """Document id -> role for what this person can see; None means everything."""
        if actor is None or actor.service:
            return None
        out = dict(self.id.shared_ids(self.kind, actor.username))
        if self.id.same(self.id.owner(), actor.username):
            rows = self.id._rows(
                "SELECT item_id FROM owners WHERE item_type = ? AND owner IN ('', ?)",
                (self.kind, actor.username),
            )
        else:
            rows = self.id._rows(
                "SELECT item_id FROM owners WHERE item_type = ? AND owner = ? COLLATE NOCASE",
                (self.kind, actor.username),
            )
        for r in rows:
            out[r["item_id"]] = "owner"
        return out

    def require(self, item_id: str, actor: Actor | None, need: str = "viewer") -> str:
        role = self.role(item_id, actor)
        if role is None:
            raise AccessError(f"No such {self.noun}", 404)
        if RANK[role] < RANK[need]:
            what = {"editor": "change it", "owner": "do that"}.get(need, "see it")
            raise AccessError(f"You can only view this {self.noun}; ask its owner if you need "
                              f"to {what}.")  # fmt: skip
        return role

    def _by(self, actor: Actor | None) -> str:
        return actor.username if actor and not actor.service else (self.id.owner() or "")

    def guard(self):
        """A dependency for the app's router: any route with the document id in its path needs
        viewer to read (GET) and editor for everything else. Routes that need more (emptying
        the trash, sharing) check ``require(..., "owner")`` themselves."""

        def check(request: Request) -> None:
            item_id = request.path_params.get(self.param)
            if not item_id:
                return
            need = "viewer" if request.method in ("GET", "HEAD") else "editor"
            try:
                self.require(item_id, actor_of(request), need)
            except AccessError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        return check

    def router(self, dependency: Any, prefix: str = "/api") -> APIRouter:
        """GET /people, GET/PUT/DELETE /shares/{id}, PUT /shares/{id}/owner."""
        r = APIRouter(prefix=prefix, dependencies=[Depends(dependency)])

        def run(fn, *args):
            try:
                return fn(*args)
            except AccessError as exc:
                raise HTTPException(exc.status, str(exc)) from exc

        class Share(BaseModel):
            username: str = Field(max_length=40)
            role: str = Field(pattern="^(viewer|editor)$")

        class Give(BaseModel):
            username: str = Field(max_length=40)

        def view(item_id: str, actor: Actor | None) -> dict:
            role = run(self.require, item_id, actor)
            return {
                "owner": self.owner_of(item_id),
                "role": role,
                "can_share": role == "owner",
                "shares": self.id.shares(self.kind, item_id),
            }

        @r.get("/people")
        async def people(request: Request) -> list[dict]:
            """People who have opened this app: who you can share with."""
            return [u for u in self.id.users() if u["role"] != "bot"]

        @r.get("/people/suggest")
        async def suggest(q: str = "", limit: int = 8) -> dict:
            """Everyone who can use this app whose username contains ``q`` (AMY-159)."""
            return await self.suggester.suggest(q, limit)

        @r.get("/shares/{item_id}")
        async def get_shares(request: Request, item_id: str) -> dict:
            return view(item_id, actor_of(request))

        @r.put("/shares/{item_id}")
        async def share(request: Request, item_id: str, body: Share) -> dict:
            actor = actor_of(request)
            run(self.require, item_id, actor, "owner")
            run(self.id.set_share, self.kind, item_id, body.username, body.role,
                self._by(actor), self.owner_of(item_id))  # fmt: skip
            return view(item_id, actor)

        @r.delete("/shares/{item_id}")
        async def unshare(request: Request, item_id: str, username: str) -> dict:
            actor = actor_of(request)
            run(self.require, item_id, actor, "owner")
            run(self.id.set_share, self.kind, item_id, username, None, self._by(actor),
                self.owner_of(item_id))  # fmt: skip
            return view(item_id, actor)

        @r.put("/shares/{item_id}/owner")
        async def give(request: Request, item_id: str, body: Give) -> dict:
            actor = actor_of(request)
            run(self.give, item_id, body.username, actor)
            return view(item_id, actor) if self.role(item_id, actor) else {"owner": body.username}

        return r
