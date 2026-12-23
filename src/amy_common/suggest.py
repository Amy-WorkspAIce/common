"""Name boxes that suggest people as you type (AMY-159).

Who can be picked: every hub account that can use this app, asked from the hub with a token
signed by the app's own hub secret (``GET <hub>/api/people/directory``; the hub gives apps its
address in ``AMY_HUB_URL``), merged with the people who have used the app here, so it still
works when the hub can't be reached. Names and photos come from Directory when it's installed.

    suggest = PeopleSuggest(identity, directory)            # directory: DirectoryPeople or None
    app.include_router(suggest.router(require_signed_in))   # GET /api/people/suggest?q=al

The frontend half is ``<PersonPicker>`` in ``@amy-workspaice/suite/people``.
"""

import logging
import os
import time
from typing import TYPE_CHECKING

import httpx
from fastapi import APIRouter, Depends

from amy_common.identity import Identity, sign_token

if TYPE_CHECKING:
    from amy_common.directory import DirectoryPeople

log = logging.getLogger(__name__)

HUB_TTL = 60
HUB_MAX = 50
SHOW_MAX = 20


class PeopleSuggest:
    def __init__(
        self,
        identity: Identity,
        directory: "DirectoryPeople | None" = None,
        hub_url: str | None = None,
        ttl: float = HUB_TTL,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.id = identity
        self.directory = directory
        self.hub_url = hub_url if hub_url is not None else os.environ.get("AMY_HUB_URL", "")
        self.hub_url = self.hub_url.rstrip("/")
        self.ttl = ttl
        self.transport = transport
        self._cache: dict[tuple[str, bool], tuple[float, list[dict] | None]] = {}

    def _call_token(self) -> str:
        now = int(time.time())
        claims = {"kind": "app-call", "iss": self.id.app_id, "aud": "hub", "exp": now + 60}
        return sign_token(self.id.secret or "", claims)

    async def from_hub(self, q: str, bots: bool = False) -> list[dict] | None:
        """``[{username, role}]`` from the hub, or None when it can't be asked."""
        if not self.hub_url or not self.id.secret:
            return None
        key = (q.lower(), bots)
        now = time.monotonic()
        hit = self._cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        found: list[dict] | None
        try:
            async with httpx.AsyncClient(timeout=4, transport=self.transport) as client:
                resp = await client.get(
                    f"{self.hub_url}/api/people/directory",
                    params={"q": q, "limit": HUB_MAX, "bots": "true" if bots else "false"},
                    headers={"Authorization": f"Bearer {self._call_token()}"},
                )
            resp.raise_for_status()
            found = [p for p in resp.json().get("people") or [] if isinstance(p, dict)]
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Couldn't ask the hub for people: %s", exc)
            found = None
        self._cache[key] = (now + (self.ttl if found is not None else 10), found)
        return found

    async def suggest(self, q: str, limit: int = 8, bots: bool = False) -> dict:
        """``{"people": [{username, role, name, photo}], "hub": bool}``: hub accounts and the
        people who used the app here whose username contains ``q``, names starting with it
        first. ``hub`` is False when only the people seen here could be listed."""
        needle = q.strip().lstrip("@").lower()[:64]
        limit = max(1, min(limit, SHOW_MAX))
        hub = await self.from_hub(needle, bots)
        people: dict[str, dict] = {}
        for p in hub or []:
            name = str(p.get("username") or "")
            if name:
                people[name.lower()] = {"username": name, "role": str(p.get("role") or "member")}
        for u in self.id.users():
            if u["role"] == "bot" and not bots:
                continue
            if needle in u["username"].lower() and u["username"].lower() not in people:
                people[u["username"].lower()] = {"username": u["username"], "role": u["role"]}
        hits = sorted(
            people.values(),
            key=lambda p: (not p["username"].lower().startswith(needle), p["username"].lower()),
        )[:limit]
        cards = {}
        if self.directory is not None and hits:
            cards = await self.directory.lookup([p["username"] for p in hits])
        for p in hits:
            card = cards.get(p["username"].lower()) or {}
            p["name"] = str(card.get("name") or "")
            p["photo"] = str(card.get("photo") or "")
        return {"people": hits, "hub": hub is not None}

    def router(self, dependency) -> APIRouter:
        r = APIRouter(dependencies=[Depends(dependency)])

        @r.get("/api/people/suggest")
        async def suggest(q: str = "", limit: int = 8, bots: bool = False) -> dict:
            """People whose username contains ``q``, for a name box (AMY-159)."""
            return await self.suggest(q, limit, bots)

        return r
