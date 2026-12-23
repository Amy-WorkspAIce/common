"""People's names and faces from the Directory app, for any app that shows usernames (AMY-197).

Usernames (assignees, @mentions, comment authors) are hub accounts. Each member has one card
about themselves in Directory; this asks Directory for those cards' public names, small photos
and roles, and keeps them for a few minutes. Without Directory installed every lookup is empty
and apps show the plain username.

    people = DirectoryPeople(settings.directory_url, settings.directory_key)
    app.include_router(people.router(require_api_key))   # GET /api/people/cards?u=kim,jo

The app's manifest asks for the service with ``"requires": {"directory": {"url_env":
"AMY_DIRECTORY_URL", "key_env": "AMY_DIRECTORY_KEY", "optional": true}}``. Only public cards
are returned (``public=1``), so a card someone made private shows as their username.
"""

import logging
import time
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Query

from amy_common.suggest import PeopleSuggest

log = logging.getLogger(__name__)

TTL = 300
MISS_TTL = 60
MAX = 200


class DirectoryPeople:
    def __init__(self, url: str | None, key: str | None, ttl: float = TTL) -> None:
        self.url = (url or "").rstrip("/")
        self.key = key or ""
        self.ttl = ttl
        self._cache: dict[str, tuple[float, dict | None]] = {}

    @property
    def available(self) -> bool:
        return bool(self.url and self.key)

    async def lookup(self, usernames: list[str]) -> dict[str, dict]:
        """``{username: {username, name, photo, card, title}}`` for the ones with a public card."""
        wanted = list(dict.fromkeys(u.strip().lower() for u in usernames if u and u.strip()))[:MAX]
        if not wanted or not self.available:
            return {}
        now = time.monotonic()
        missing = [u for u in wanted if u not in self._cache or self._cache[u][0] < now]
        if missing:
            found = await self._fetch(missing)
            if found is not None:
                for u in missing:
                    p = found.get(u)
                    self._cache[u] = (now + (self.ttl if p else MISS_TTL), p)
        out = {}
        for u in wanted:
            hit = self._cache.get(u)
            if hit and hit[1]:
                out[u] = hit[1]
        return out

    async def _fetch(self, usernames: list[str]) -> dict[str, dict] | None:
        try:
            async with httpx.AsyncClient(timeout=4) as client:
                resp = await client.get(
                    f"{self.url}/api/people",
                    params={"u": ",".join(usernames), "public": "1"},
                    headers={"Authorization": f"Bearer {self.key}"},
                )
            resp.raise_for_status()
            people = resp.json().get("people") or {}
            return {str(k).lower(): v for k, v in people.items() if isinstance(v, dict)}
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Couldn't reach Directory for people: %s", exc)
            return None

    def forget(self) -> None:
        self._cache.clear()

    def router(self, dependency, identity=None) -> APIRouter:
        """``GET /api/people/cards``, and with ``identity`` also ``GET /api/people/suggest``
        (``PeopleSuggest``, AMY-159)."""
        r = APIRouter(dependencies=[Depends(dependency)])
        if identity is not None:
            r.include_router(PeopleSuggest(identity, self).router(dependency))

        @r.get("/api/people/cards")
        async def people(u: Annotated[list[str], Query(max_length=MAX)] = ()) -> dict:
            """Names and faces for usernames, from their Directory cards."""
            names = [x for v in u for x in v.split(",")]
            return {"available": self.available, "people": await self.lookup(names)}

        return r
