"""Hub service accounts for apps without accounts of their own (Sheets, Slides, Tavern).

The hub pushes each service account it gives the app: ``PUT /api/service-accounts/hub/<id>``
with the account's name, its key's SHA-256 and ``grants: {"scopes": [...]}`` (AMY-116). The app
keeps them in a small database of their own (``service-accounts.db``, so exports never carry
them), and from then on the account's key works with exactly those scopes. Everything else
stays with the app's main key.

    accounts = HubAccounts(data_dir / "service-accounts.db", "Sheets", SCOPES)
    app.include_router(accounts.router(require_api_key))
    # in require_api_key, for a token that isn't the main key:
    actor = accounts.authorize(request, token)  # 401 if unknown, 403 naming a missing scope

Add ``HubAccounts.RULES`` to the app's ScopeMap rules: its own routes are never grantable,
except asking who you are.
"""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from amy_common.identity import Actor, use
from amy_common.scopes import ANY, NEVER, OLD_GRANT, ScopeMap

ACCOUNT_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
PREFIX = "amy_"
TOUCH_EVERY = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    scopes TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_used_at REAL
);
CREATE TABLE IF NOT EXISTS hub_sponsors (
    name TEXT PRIMARY KEY COLLATE NOCASE,
    sponsor TEXT NOT NULL
);
"""


class HubAccount(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    key_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    grants: dict = Field(default_factory=dict)
    sponsor: str | None = Field(default=None, max_length=60)


class HubAccounts:
    RULES = [
        ("GET /api/service-accounts/me", ANY),
        ("GET /api/scopes", ANY),
        ("* /api/service-accounts*", NEVER),
    ]

    def __init__(self, path: Path, app_name: str, scopes: ScopeMap) -> None:
        self.path = Path(path)
        self.app_name = app_name
        self.scopes = scopes
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def put(
        self, account_id: str, name: str, key_hash: str, grants: dict, sponsor: str | None = None
    ) -> list[str]:
        """Add or update an account. ``sponsor`` is the hub person it works for (AMY-183).
        Returns notes for the hub (scopes this app lacks)."""
        if not ACCOUNT_ID.match(account_id or ""):
            raise ValueError("Bad account id.")
        if not HEX64.match(key_hash or ""):
            raise ValueError("key_hash is the key's SHA-256 in hex.")
        name = " ".join(str(name or "").split())[:60] or account_id
        grants = grants or {}
        if "scopes" in grants:
            have, unknown = self.scopes.known([str(s) for s in grants.get("scopes") or []])
        else:
            have, unknown = [OLD_GRANT], []
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO hub_accounts VALUES (?, ?, ?, ?, ?, NULL) ON CONFLICT(id) DO UPDATE "
                "SET name = excluded.name, key_hash = excluded.key_hash, scopes = excluded.scopes",
                (account_id, name, key_hash, json.dumps(sorted(set(have))), time.time()),
            )
            if sponsor:
                conn.execute(
                    "INSERT INTO hub_sponsors VALUES (?, ?) ON CONFLICT(name) "
                    "DO UPDATE SET sponsor = excluded.sponsor",
                    (name, sponsor.strip()[:60]),
                )
        notes = [f"{self.app_name} has no scope {s}" for s in unknown]
        if OLD_GRANT in have:
            notes.append(f"{self.app_name}: the grant has no scopes, so it may do nothing; "
                         "update the Admin Dashboard")  # fmt: skip
        return notes

    def sponsor_of(self, name: str) -> str | None:
        """The hub person this account works for, if the hub said."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT sponsor FROM hub_sponsors WHERE name = ?", (name,)
            ).fetchone()
        return row["sponsor"] if row else None

    def remove(self, account_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM hub_accounts WHERE id = ?", (account_id,)).rowcount > 0

    def all(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, scopes, created_at, last_used_at FROM hub_accounts ORDER BY name"
            ).fetchall()
        return [dict(r) | {"scopes": json.loads(r["scopes"])} for r in rows]

    def check(self, token: str) -> Actor | None:
        """The account a key belongs to, as a bot with its scopes; None if it isn't one."""
        if not token.startswith(PREFIX):
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, key_hash, scopes, last_used_at FROM hub_accounts "
                "WHERE key_hash = ?",
                (digest,),
            ).fetchone()
            if row is None or not secrets.compare_digest(row["key_hash"], digest):
                return None
            if time.time() - (row["last_used_at"] or 0) > TOUCH_EVERY:
                conn.execute(
                    "UPDATE hub_accounts SET last_used_at = ? WHERE id = ?",
                    (time.time(), row["id"]),
                )
        return Actor(row["name"], "bot", frozenset(json.loads(row["scopes"])))

    def authorize(self, request: Request, token: str) -> Actor:
        """For a token that isn't the main key: the account, if the route's scope is among its
        scopes. 401 for an unknown key, 403 (naming the scope) for a missing scope."""
        actor = self.check(token) if token else None
        if actor is None:
            raise HTTPException(401, "Missing or invalid API key",
                                headers={"WWW-Authenticate": "Bearer"})  # fmt: skip
        request.state.actor = actor
        request.state.scopes = actor.scopes
        use(actor)
        self.scopes.check(request)
        return actor

    def router(self, dependency: Callable) -> APIRouter:
        """PUT/DELETE /api/service-accounts/hub/{id} (the main key: the hub), and for any key
        GET /api/service-accounts/me and GET /api/scopes."""
        r = APIRouter(dependencies=[Depends(dependency)])

        def hub_only(request: Request) -> None:
            if getattr(request.state, "scopes", None) is not None:
                raise HTTPException(403, "Only the hub (with this app's main key) manages these.")

        @r.put("/api/service-accounts/hub/{account_id}")
        async def put_account(request: Request, account_id: str, body: HubAccount) -> dict:
            hub_only(request)
            try:
                notes = self.put(account_id, body.name, body.key_hash, body.grants, body.sponsor)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            return {"ok": True, "notes": notes}

        @r.delete("/api/service-accounts/hub/{account_id}", status_code=204)
        async def remove_account(request: Request, account_id: str) -> Response:
            hub_only(request)
            self.remove(account_id)
            return Response(status_code=204)

        @r.get("/api/service-accounts/me")
        async def me(request: Request) -> dict:
            """Who this key is and what it may do (``scopes`` null: the main key, no limit)."""
            actor = getattr(request.state, "actor", None)
            scopes = getattr(request.state, "scopes", None)
            return {"username": actor.username if actor else "main key", "app": self.app_name,
                    "scopes": sorted(scopes) if scopes is not None else None}  # fmt: skip

        @r.get("/api/scopes")
        async def scopes() -> list[dict]:
            """Everything a service account can be given here (also in the app's manifest)."""
            return self.scopes.manifest()

        return r
