"""Signing people in through the hub, for apps without sharing yet (Sheets, Slides).

Everyone signed in sees everything in the app; what changes is that the app's key no longer
reaches the browser, and Home can call the app as the person with an access token (ADR-0017).

    people = People(data_dir / "accounts.db", settings.hub_secret, "sheets", "Sheets", "shs_")
    app.include_router(people.router())   # POST /api/auth/hub, POST /api/auth/sign-out

``router(on_deleted=fn)`` also serves the hub's account events, each a signed, single-use token:
``POST /api/auth/hub/account-deleted`` (the person's sessions and shares here end, then
``fn(username)`` removes what the app keeps for them) and ``POST /api/auth/hub/account-changed``
(an admin changed their role, or reset their password: sessions already open take the new role
from their next request, or end). Apps on ``Identity`` directly mount
``account_events(identity, fn)`` instead.

In the app's auth dependency, after the main key: ``people.actor(token)`` is the person (a
session or an access token) or None.
"""

import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from amy_common.identity import AccessError, Actor, Identity


class People:
    def __init__(self, path: Path, hub_secret: str | None, app_id: str, app_name: str,
                 session_prefix: str):  # fmt: skip
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.identity = Identity(self._connect, hub_secret, app_id, app_name, session_prefix,
                                 "\0no-keys\0")  # fmt: skip

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def actor(self, token: str) -> Actor | None:
        """The person a session or access token stands for, or None."""
        if not token or token.startswith("amy_"):
            return None
        if token.startswith(self.identity.session_prefix):
            return self.identity.session(token)
        return self.identity.access(token)

    def router(self, on_deleted: Callable[[str], None] | None = None) -> APIRouter:
        r = APIRouter()
        r.include_router(account_events(self.identity, on_deleted))

        class HubSignIn(BaseModel):
            token: str = Field(max_length=4000)

        @r.post("/api/auth/hub")
        async def sign_in(body: HubSignIn) -> dict:
            """Exchange the hub's sign-in token (from Open) for a session here."""
            try:
                session, actor, _ = self.identity.sign_in(body.token)
            except AccessError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            return {"session": session, "user": {"username": actor.username, "role": actor.role}}

        @r.post("/api/auth/sign-out")
        async def sign_out(request: Request) -> dict:
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer " + self.identity.session_prefix):
                self.identity.sign_out(auth[7:])
            return {"signed_out": True}

        return r


class HubEvent(BaseModel):
    token: str = Field(max_length=4000)


def account_events(
    identity: Identity, on_deleted: Callable[[str], None] | None = None
) -> APIRouter:
    """The hub's account events, each ``{"token"}`` signed with the app's hub secret, single use:
    ``POST /api/auth/hub/account-deleted`` (the hub deleted an account) and
    ``POST /api/auth/hub/account-changed`` (its role here, ``role``, changed, or ``sign_out``)."""
    r = APIRouter()

    @r.post("/api/auth/hub/account-changed")
    async def account_changed(body: HubEvent) -> dict:
        try:
            claims = identity.verify(body.token, kind="account-changed")
        except AccessError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        name, role = claims["name"], str(claims.get("role") or "member")
        sign_out = claims.get("sign_out") is True
        identity.account_changed(name, role, sign_out)
        return {"changed": name, "role": "admin" if role == "admin" else "member",
                "signed_out": sign_out}  # fmt: skip

    @r.post("/api/auth/hub/account-deleted")
    async def account_deleted(body: HubEvent) -> dict:
        try:
            claims = identity.verify(body.token, kind="account-deleted")
        except AccessError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        name = claims["name"]
        identity.forget_person(name)
        if on_deleted is not None:
            on_deleted(name)
        return {"forgotten": name}

    return r
