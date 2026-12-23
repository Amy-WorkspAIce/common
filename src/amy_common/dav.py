"""CalDAV and CardDAV for phones and desktop apps: one small WebDAV server that an app plugs its
calendars or address books into.

The app gives a ``DavBackend``. ``dav_router`` serves discovery (``/.well-known/caldav`` or
``/.well-known/carddav``, the principal, the home set), PROPFIND, REPORT (multiget, query and
sync-collection), GET, PUT and DELETE under ``/dav``, plus ``/api/dav`` for the app's own page to
list, make and revoke app passwords.

People sign in to ``/dav`` with HTTP Basic: their username and an **app password** made in the
app (shown once, stored hashed, revocable), never their hub password. Each app keeps its own:
a phone adds a calendar account and a contacts account separately anyway, and a phone syncing
every few minutes keeps working while the hub is down or updating.

Sync tokens and ctags come from the collection's items and their etags, so a backend only lists
what it has; ``DavStore`` remembers what each token saw (to answer sync-collection) and the
names clients chose for items they made.
"""

import base64
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, unquote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

D = "DAV:"
CAL = "urn:ietf:params:xml:ns:caldav"
CARD = "urn:ietf:params:xml:ns:carddav"
CS = "http://calendarserver.org/ns/"
ICAL = "http://apple.com/ns/ical/"
for _prefix, _uri in (("d", D), ("c", CAL), ("card", CARD), ("cs", CS), ("ical", ICAL)):
    ET.register_namespace(_prefix, _uri)

MAX_BODY = 8 * 1024 * 1024
TOKENS_KEPT = 30
FAILS_ALLOWED = 10
FAIL_WINDOW = 600
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_passwords (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE,
    label TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used REAL
);
CREATE INDEX IF NOT EXISTS app_passwords_of ON app_passwords(username);
CREATE TABLE IF NOT EXISTS dav_names (
    collection TEXT NOT NULL,
    name TEXT NOT NULL,
    item_id TEXT NOT NULL,
    PRIMARY KEY (collection, name)
);
CREATE INDEX IF NOT EXISTS dav_names_item ON dav_names(collection, item_id);
CREATE TABLE IF NOT EXISTS dav_uids (
    collection TEXT NOT NULL,
    item_id TEXT NOT NULL,
    uid TEXT NOT NULL,
    PRIMARY KEY (collection, item_id)
);
CREATE TABLE IF NOT EXISTS dav_tokens (
    collection TEXT NOT NULL,
    token TEXT NOT NULL,
    items TEXT NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (collection, token)
);
"""


UID_LINE = re.compile(r"(?m)^(UID[;:](?:[^:\r\n]*:)?)[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*")


def _uid_in(body: str) -> str | None:
    """The (first) UID of a vCard or iCalendar body, unfolded."""
    m = UID_LINE.search(body)
    if m is None:
        return None
    value = re.sub(r"\r?\n[ \t]", "", m.group(0))[len(m.group(1)) :].strip()
    return value[:300] or None


def _ical_text(value: str) -> str:
    return value.replace("\r", "").replace("\n", "")


class DavError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Collection:
    id: str
    name: str
    read_only: bool = False
    color: str = ""
    description: str = ""


class DavBackend(Protocol):
    """What an app gives ``dav_router``. Every call is for one signed-in person; ``act`` runs
    first in each request, so the app's own access rules apply to everything after it."""

    kind: str
    extension: str
    content_type: str

    def act(self, username: str) -> bool: ...

    async def collections(self, username: str) -> list[Collection]: ...

    async def items(self, username: str, collection: str) -> dict[str, str]: ...

    async def get(self, username: str, collection: str, item_id: str) -> str | None: ...

    async def put(self, username: str, collection: str, item_id: str | None, body: str) -> str: ...

    async def delete(self, username: str, collection: str, item_id: str) -> None: ...


def password_hash(password: str) -> str:
    return hashlib.sha256(password.strip().replace(" ", "").lower().encode()).hexdigest()


def new_password() -> str:
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(5))


class DavStore:
    """App passwords, the names clients gave items, and what each sync token saw."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def passwords(self, username: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, label, created_at, last_used FROM app_passwords "
                "WHERE username = ? ORDER BY created_at",
                (username,),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_password(self, username: str, label: str) -> tuple[dict, str]:
        label = " ".join((label or "").split())[:60] or "Phone"
        password = new_password()
        row = {"id": uuid.uuid4().hex[:12], "label": label, "created_at": time.time(),
               "last_used": None}  # fmt: skip
        with self._db() as db:
            if (
                db.execute(
                    "SELECT COUNT(*) FROM app_passwords WHERE username = ?", (username,)
                ).fetchone()[0]
                >= 20
            ):
                raise DavError("You have 20 app passwords. Revoke one you don't use first.")
            db.execute(
                "INSERT INTO app_passwords (id, username, label, hash, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (row["id"], username, label, password_hash(password), row["created_at"]),
            )
        return row, password

    def revoke(self, username: str, password_id: str) -> None:
        with self._db() as db:
            gone = db.execute(
                "DELETE FROM app_passwords WHERE id = ? AND username = ?",
                (password_id, username),
            ).rowcount
        if not gone:
            raise DavError("No such app password.", 404)

    def forget_person(self, username: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM app_passwords WHERE username = ?", (username,))
            db.execute(
                "DELETE FROM dav_names WHERE collection LIKE ? ESCAPE '\\'",
                (_like_prefix(username),),
            )
            for table in ("dav_tokens", "dav_uids"):
                db.execute(
                    f"DELETE FROM {table} WHERE collection LIKE ? ESCAPE '\\'",  # noqa: S608
                    (_like_prefix(username),),
                )

    def blocked(self, who: str) -> bool:
        cutoff = time.time() - FAIL_WINDOW
        with self._lock:
            fails = [t for t in self._fails.get(who, []) if t > cutoff]
            self._fails[who] = fails
            return len(fails) >= FAILS_ALLOWED

    def check(self, username: str, password: str) -> bool:
        """True when ``password`` is one of ``username``'s app passwords."""
        if not username or not password or self.blocked(username.casefold()):
            return False
        with self._db() as db:
            row = db.execute(
                "SELECT id, last_used FROM app_passwords WHERE username = ? AND hash = ?",
                (username, password_hash(password)),
            ).fetchone()
            if row and (row["last_used"] or 0) < time.time() - 300:
                db.execute(
                    "UPDATE app_passwords SET last_used = ? WHERE id = ?", (time.time(), row["id"])
                )
        if row is None:
            with self._lock:
                self._fails.setdefault(username.casefold(), []).append(time.time())
            return False
        return True

    def names(self, collection: str) -> dict[str, str]:
        """Item id -> the name a client chose for it."""
        with self._db() as db:
            rows = db.execute(
                "SELECT name, item_id FROM dav_names WHERE collection = ?", (collection,)
            ).fetchall()
        return {r["item_id"]: r["name"] for r in rows}

    def item_of(self, collection: str, name: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT item_id FROM dav_names WHERE collection = ? AND name = ?",
                (collection, name),
            ).fetchone()
        return row["item_id"] if row else None

    def remember(self, collection: str, name: str, item_id: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO dav_names (collection, name, item_id) VALUES (?, ?, ?)",
                (collection, name, item_id),
            )

    def uid_of(self, collection: str, item_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT uid FROM dav_uids WHERE collection = ? AND item_id = ?",
                (collection, item_id),
            ).fetchone()
        return row["uid"] if row else None

    def keep_uid(self, collection: str, item_id: str, uid: str | None) -> None:
        """The UID a client gave an item, to hand back unchanged (clients match on it)."""
        with self._db() as db:
            if uid:
                db.execute(
                    "INSERT OR REPLACE INTO dav_uids (collection, item_id, uid) VALUES (?, ?, ?)",
                    (collection, item_id, uid),
                )
            else:
                db.execute(
                    "DELETE FROM dav_uids WHERE collection = ? AND item_id = ?",
                    (collection, item_id),
                )

    def forget_name(self, collection: str, name: str) -> None:
        with self._db() as db:
            db.execute(
                "DELETE FROM dav_names WHERE collection = ? AND name = ?", (collection, name)
            )

    def token(self, collection: str, items: dict[str, str]) -> str:
        """The sync token for this state of the collection (also its ctag)."""
        digest = hashlib.sha256(json.dumps(sorted(items.items())).encode()).hexdigest()[:24]
        token = f"http://amy-workspaice/sync/{digest}"
        with self._db() as db:
            seen = db.execute(
                "SELECT 1 FROM dav_tokens WHERE collection = ? AND token = ?", (collection, token)
            ).fetchone()
            if seen is None:
                db.execute(
                    "INSERT INTO dav_tokens (collection, token, items, at) VALUES (?, ?, ?, ?)",
                    (collection, token, json.dumps(items), time.time()),
                )
                db.execute(
                    "DELETE FROM dav_tokens WHERE collection = ? AND token NOT IN (SELECT token "
                    "FROM dav_tokens WHERE collection = ? ORDER BY at DESC LIMIT ?)",
                    (collection, collection, TOKENS_KEPT),
                )
        return token

    def changes(
        self, collection: str, token: str, items: dict[str, str]
    ) -> tuple[list[str], list[str]] | None:
        """Names changed and names removed since ``token``, or None if the token is unknown."""
        with self._db() as db:
            row = db.execute(
                "SELECT items FROM dav_tokens WHERE collection = ? AND token = ?",
                (collection, token),
            ).fetchone()
        if row is None:
            return None
        before: dict[str, str] = json.loads(row["items"])
        changed = [n for n, etag in items.items() if before.get(n) != etag]
        removed = [n for n in before if n not in items]
        return changed, removed


def _like_prefix(username: str) -> str:
    return username.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def _q(name: str) -> str:
    return quote(name, safe="@.-_~+")


def _tag(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _el(parent: ET.Element, ns: str, name: str, text: str | None = None) -> ET.Element:
    e = ET.SubElement(parent, _tag(ns, name))
    if text is not None:
        e.text = text
    return e


def _href(parent: ET.Element, path: str) -> None:
    _el(parent, D, "href", path)


def _xml(root: ET.Element) -> bytes:
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8")


def _multistatus(root: ET.Element, extra: dict | None = None) -> Response:
    headers = {"DAV": "1, 3, addressbook, calendar-access"} | (extra or {})
    return Response(_xml(root), 207, media_type="application/xml; charset=utf-8", headers=headers)


def _parse(body: bytes) -> ET.Element | None:
    if not body.strip():
        return None
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise HTTPException(400, "DTDs and entities aren't accepted.")
    try:
        return ET.fromstring(body)  # noqa: S314
    except ET.ParseError as exc:
        raise HTTPException(400, "That isn't XML.") from exc


def _wanted(root: ET.Element | None) -> list[str] | None:
    """The properties asked for, as ``{ns}name``; None for allprop or an empty body."""
    if root is None:
        return None
    prop = root.find(_tag(D, "prop"))
    if prop is None:
        return None
    return [child.tag for child in prop]


def _etag(value: str) -> str:
    return '"' + value.replace('"', "") + '"'


def _strip_etag(value: str) -> str:
    return value.strip().removeprefix("W/").strip('"')


def _response(
    multistatus: ET.Element, href: str, found: dict[str, object], wanted: list[str] | None
) -> None:
    """One ``<response>``: the properties found (200) and the ones asked for but unknown (404).
    A value is text, a callable that fills the property element, or None for an empty one."""
    resp = _el(multistatus, D, "response")
    _href(resp, href)
    names = list(found) if wanted is None else wanted
    ok = [n for n in names if n in found]
    missing = [n for n in names if n not in found]
    if ok:
        stat = _el(resp, D, "propstat")
        prop = _el(stat, D, "prop")
        for n in ok:
            e = ET.SubElement(prop, n)
            value = found[n]
            if callable(value):
                value(e)
            elif value is not None:
                e.text = str(value)
        _el(stat, D, "status", "HTTP/1.1 200 OK")
    if missing:
        stat = _el(resp, D, "propstat")
        prop = _el(stat, D, "prop")
        for n in missing:
            ET.SubElement(prop, n)
        _el(stat, D, "status", "HTTP/1.1 404 Not Found")


class PasswordIn(BaseModel):
    label: str = Field(default="", max_length=60)


def dav_router(
    backend: DavBackend,
    store: DavStore,
    app_name: str,
    require: Callable[..., Awaitable[None]],
    me: Callable[[], str | None],
) -> APIRouter:
    """Routes for ``/dav``, the well-known address and ``/api/dav`` (app passwords).

    ``require`` is the app's usual ``/api`` dependency; ``me`` names the person signed in to
    the app (None for keys and bots, which can't make app passwords)."""
    card = backend.kind == "carddav"
    home_prop = _tag(CARD, "addressbook-home-set") if card else _tag(CAL, "calendar-home-set")
    r = APIRouter()
    api = APIRouter(prefix="/api/dav", dependencies=[Depends(require)])

    def person() -> str:
        name = me()
        if not name:
            raise HTTPException(403, "Phone sync is for people signed in, not keys or bots.")
        return name

    @api.get("")
    async def dav_info() -> dict:
        name = person()
        return {
            "kind": backend.kind,
            "path": "/dav/",
            "username": name,
            "passwords": store.passwords(name),
        }

    @api.post("/passwords")
    async def make_password(body: PasswordIn) -> dict:
        name = person()
        try:
            row, password = store.create_password(name, body.label)
        except DavError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return row | {"password": password, "username": name}

    @api.delete("/passwords/{password_id}", status_code=204)
    async def revoke_password(password_id: str) -> Response:
        try:
            store.revoke(person(), password_id)
        except DavError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        return Response(status_code=204)

    r.include_router(api)

    def unauthorized() -> Response:
        return Response(
            "Sign in with your username and an app password made in "
            f"{app_name} (Settings > Phone sync).",
            401,
            headers={"WWW-Authenticate": f'Basic realm="{app_name}", charset="UTF-8"'},
        )

    def signed_in(request: Request) -> str | None:
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("basic "):
            return None
        try:
            raw = base64.b64decode(header[6:].strip()).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
        username, _, password = raw.partition(":")
        username = username.strip()
        if not store.check(username, password) or not backend.act(username):
            return None
        return username

    def same(a: str, b: str) -> bool:
        return a.casefold() == b.casefold()

    def home(user: str) -> str:
        return f"/dav/home/{_q(user)}/"

    def principal(user: str) -> str:
        return f"/dav/principals/{_q(user)}/"

    def coll_key(user: str, coll: str) -> str:
        return f"{user.casefold()}/{coll}"

    def name_for(item_id: str, names: dict[str, str]) -> str:
        return names.get(item_id) or f"{item_id}{backend.extension}"

    def principal_props(user: str) -> dict[str, object]:
        def home_set(e):
            _href(e, home(user))

        def me_href(e):
            _href(e, principal(user))

        def principal_type(e):
            _el(e, D, "collection")
            _el(e, D, "principal")

        def collections_set(e):
            _href(e, "/dav/principals/")

        return {
            _tag(D, "current-user-principal"): me_href,
            _tag(D, "principal-URL"): me_href,
            _tag(D, "displayname"): user,
            _tag(D, "resourcetype"): principal_type,
            _tag(D, "principal-collection-set"): collections_set,
            home_prop: home_set,
        }

    def privileges(read_only: bool):
        def fill(e):
            for p in ("read",) if read_only else ("read", "write", "write-content", "bind",
                                                    "unbind"):  # fmt: skip
                priv = _el(e, D, "privilege")
                _el(priv, D, p)
            if not read_only:
                priv = _el(e, D, "privilege")
                _el(priv, D, "write-properties")

        return fill

    def collection_props(user: str, c: Collection, token: str) -> dict[str, object]:
        def kind(e):
            _el(e, D, "collection")
            _el(e, CARD if card else CAL, "addressbook" if card else "calendar")

        def components(e):
            comp = _el(e, CAL, "comp")
            comp.set("name", "VEVENT")

        def address_data(e):
            ad = _el(e, CARD, "address-data-type")
            ad.set("content-type", "text/vcard")
            ad.set("version", "3.0")

        def reports(e):
            names = ["sync-collection"] + (
                ["addressbook-multiget", "addressbook-query"]
                if card
                else ["calendar-multiget", "calendar-query"]
            )
            for n in names:
                sr = _el(e, D, "supported-report")
                rep = _el(sr, D, "report")
                _el(rep, D if n == "sync-collection" else (CARD if card else CAL), n)

        def owner(e):
            _href(e, principal(user))

        found: dict[str, object] = {
            _tag(D, "resourcetype"): kind,
            _tag(D, "displayname"): c.name,
            _tag(D, "sync-token"): token,
            _tag(CS, "getctag"): token,
            _tag(D, "supported-report-set"): reports,
            _tag(D, "current-user-privilege-set"): privileges(c.read_only),
            _tag(D, "owner"): owner,
            _tag(D, "current-user-principal"): lambda e: _href(e, principal(user)),
        }
        if card:
            found[_tag(CARD, "supported-address-data")] = address_data
            found[_tag(CARD, "addressbook-description")] = c.description or c.name
            found[_tag(CARD, "max-resource-size")] = str(MAX_BODY)
        else:
            found[_tag(CAL, "supported-calendar-component-set")] = components
            found[_tag(CAL, "calendar-description")] = c.description or c.name
            found[_tag(CAL, "max-resource-size")] = str(MAX_BODY)
            if c.color:
                found[_tag(ICAL, "calendar-color")] = c.color
        return found

    def home_props(user: str) -> dict[str, object]:
        return {
            _tag(D, "resourcetype"): lambda e: _el(e, D, "collection"),
            _tag(D, "displayname"): app_name,
            _tag(D, "current-user-principal"): lambda e: _href(e, principal(user)),
            _tag(D, "current-user-privilege-set"): privileges(True),
            _tag(D, "owner"): lambda e: _href(e, principal(user)),
        }

    async def find(user: str, coll: str) -> Collection:
        for c in await backend.collections(user):
            if c.id == coll:
                return c
        raise HTTPException(404, "No such collection.")

    async def listing(user: str, coll: str) -> tuple[dict[str, str], dict[str, str]]:
        """name -> etag, and name -> item id, for everything in the collection."""
        items = await backend.items(user, coll)
        names = store.names(coll_key(user, coll))
        by_name = {name_for(i, names): e for i, e in items.items()}
        ids = {name_for(i, names): i for i in items}
        return by_name, ids

    def item_props(etag: str, body: str | None) -> dict[str, object]:
        found: dict[str, object] = {
            _tag(D, "getetag"): _etag(etag),
            _tag(D, "getcontenttype"): backend.content_type,
            _tag(D, "resourcetype"): None,
        }
        if body is not None:
            found[_tag(CARD, "address-data") if card else _tag(CAL, "calendar-data")] = body
        return found

    def data_tag() -> str:
        return _tag(CARD, "address-data") if card else _tag(CAL, "calendar-data")

    async def item_body(user: str, coll: str, item_id: str) -> str | None:
        try:
            body = await backend.get(user, coll, item_id)
        except DavError:
            return None
        uid = store.uid_of(coll_key(user, coll), item_id) if body else None
        if uid and body:
            body = UID_LINE.sub(lambda m: m.group(1) + _ical_text(uid), body)
        return body

    def depth(request: Request, default: str = "0") -> str:
        return (request.headers.get("depth") or default).strip().lower()

    def split(path: str) -> list[str]:
        return [unquote(p) for p in path.strip("/").split("/") if p]

    async def propfind(request: Request, parts: list[str]) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        wanted = _wanted(_parse(await request.body()))
        ms = ET.Element(_tag(D, "multistatus"))
        d = depth(request)
        if not parts or parts == ["principals"]:
            href = "/dav/" if not parts else "/dav/principals/"
            props = principal_props(user) | {
                _tag(D, "resourcetype"): lambda e: _el(e, D, "collection")
            }
            _response(ms, href, props, wanted)
            return _multistatus(ms)
        if parts[0] == "principals":
            if not same(parts[1], user):
                raise HTTPException(403, "That's someone else's account.")
            _response(ms, principal(user), principal_props(user), wanted)
            return _multistatus(ms)
        if parts[0] != "home" or len(parts) < 2:
            raise HTTPException(404, "Not found")
        if not same(parts[1], user):
            raise HTTPException(403, "That's someone else's account.")
        if len(parts) == 2:
            _response(ms, home(user), home_props(user), wanted)
            if d != "0":
                for c in await backend.collections(user):
                    by_name, _ = await listing(user, c.id)
                    token = store.token(coll_key(user, c.id), by_name)
                    href = f"{home(user)}{_q(c.id)}/"
                    _response(ms, href, collection_props(user, c, token), wanted)
            return _multistatus(ms)
        coll = parts[2]
        c = await find(user, coll)
        by_name, ids = await listing(user, coll)
        base = f"{home(user)}{_q(coll)}/"
        if len(parts) == 3:
            token = store.token(coll_key(user, coll), by_name)
            _response(ms, base, collection_props(user, c, token), wanted)
            if d != "0":
                want_data = wanted is not None and data_tag() in wanted
                for name, etag in sorted(by_name.items()):
                    body = await item_body(user, coll, ids[name]) if want_data else None
                    _response(ms, base + _q(name), item_props(etag, body), wanted)
            return _multistatus(ms)
        name = parts[3]
        if name not in by_name:
            raise HTTPException(404, "No such item.")
        want_data = wanted is not None and data_tag() in wanted
        body = await item_body(user, coll, ids[name]) if want_data else None
        _response(ms, base + _q(name), item_props(by_name[name], body), wanted)
        return _multistatus(ms)

    async def report(request: Request, parts: list[str]) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        root = _parse(await request.body())
        if root is None:
            raise HTTPException(400, "A REPORT needs a body.")
        if len(parts) < 3 or parts[0] != "home" or not same(parts[1], user):
            if parts and parts[0] == "principals":
                return _multistatus(ET.Element(_tag(D, "multistatus")))
            raise HTTPException(403, "Reports run on a calendar or address book.")
        coll = parts[2]
        await find(user, coll)
        by_name, ids = await listing(user, coll)
        base = f"{home(user)}{_q(coll)}/"
        wanted = _wanted(root)
        want_data = wanted is None or data_tag() in wanted
        ms = ET.Element(_tag(D, "multistatus"))
        kind = root.tag.split("}", 1)[-1]
        if kind in ("calendar-multiget", "addressbook-multiget"):
            for h in root.findall(_tag(D, "href")):
                path = unquote(urlsplit((h.text or "").strip()).path)
                name = path.rstrip("/").rsplit("/", 1)[-1]
                href = base + _q(name)
                if name not in by_name:
                    resp = _el(ms, D, "response")
                    _href(resp, href)
                    _el(resp, D, "status", "HTTP/1.1 404 Not Found")
                    continue
                body = await item_body(user, coll, ids[name]) if want_data else None
                _response(ms, href, item_props(by_name[name], body), wanted)
            return _multistatus(ms)
        if kind in ("calendar-query", "addressbook-query"):
            for name, etag in sorted(by_name.items()):
                body = await item_body(user, coll, ids[name]) if want_data else None
                _response(ms, base + _q(name), item_props(etag, body), wanted)
            return _multistatus(ms)
        if kind == "sync-collection":
            given = (root.findtext(_tag(D, "sync-token")) or "").strip()
            key = coll_key(user, coll)
            if given:
                found = store.changes(key, given, by_name)
                if found is None:
                    err = ET.Element(_tag(D, "error"))
                    _el(err, D, "valid-sync-token")
                    return Response(_xml(err), 403, media_type="application/xml; charset=utf-8")
                changed, removed = found
            else:
                changed, removed = sorted(by_name), []
            for name in changed:
                body = await item_body(user, coll, ids[name]) if want_data else None
                _response(ms, base + _q(name), item_props(by_name[name], body), wanted)
            for name in removed:
                resp = _el(ms, D, "response")
                _href(resp, base + _q(name))
                _el(resp, D, "status", "HTTP/1.1 404 Not Found")
            _el(ms, D, "sync-token", store.token(key, by_name))
            return _multistatus(ms)
        raise HTTPException(403, f"{kind} isn't supported.")

    async def get_item(request: Request, parts: list[str], head: bool) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        if len(parts) != 4 or parts[0] != "home" or not same(parts[1], user):
            raise HTTPException(404, "Not found")
        coll, name = parts[2], parts[3]
        await find(user, coll)
        by_name, ids = await listing(user, coll)
        if name not in by_name:
            raise HTTPException(404, "No such item.")
        body = await item_body(user, coll, ids[name])
        if body is None:
            raise HTTPException(404, "No such item.")
        return Response(
            b"" if head else body.encode(),
            200,
            media_type=backend.content_type,
            headers={"ETag": _etag(by_name[name])},
        )

    async def put_item(request: Request, parts: list[str]) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        if len(parts) != 4 or parts[0] != "home" or not same(parts[1], user):
            raise HTTPException(403, "Items go in a calendar or address book.")
        coll, name = parts[2], parts[3]
        c = await find(user, coll)
        if c.read_only:
            raise HTTPException(403, f"{c.name} is read-only here.")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "That's too big.")
        try:
            body = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(415, "Send UTF-8 text.") from exc
        by_name, ids = await listing(user, coll)
        exists = name in by_name
        none_match = (request.headers.get("if-none-match") or "").strip()
        if none_match == "*" and exists:
            return Response(status_code=412)
        match = request.headers.get("if-match")
        if match is not None and (
            not exists
            or (
                match.strip() != "*"
                and _strip_etag(by_name[name]) not in {_strip_etag(m) for m in match.split(",")}
            )
        ):
            return Response(status_code=412)
        key = coll_key(user, coll)
        try:
            item_id = await backend.put(user, coll, ids.get(name), body)
        except DavError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        if name != f"{item_id}{backend.extension}":
            store.remember(key, name, item_id)
        store.keep_uid(key, item_id, _uid_in(body))
        return Response(status_code=204 if exists else 201)

    async def delete_item(request: Request, parts: list[str]) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        if len(parts) != 4 or parts[0] != "home" or not same(parts[1], user):
            raise HTTPException(403, "Only items can be deleted here.")
        coll, name = parts[2], parts[3]
        c = await find(user, coll)
        if c.read_only:
            raise HTTPException(403, f"{c.name} is read-only here.")
        by_name, ids = await listing(user, coll)
        if name not in by_name:
            raise HTTPException(404, "No such item.")
        match = request.headers.get("if-match")
        if (
            match is not None
            and match.strip() != "*"
            and _strip_etag(by_name[name]) not in {_strip_etag(m) for m in match.split(",")}
        ):
            return Response(status_code=412)
        try:
            await backend.delete(user, coll, ids[name])
        except DavError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        store.forget_name(coll_key(user, coll), name)
        store.keep_uid(coll_key(user, coll), ids[name], None)
        return Response(status_code=204)

    def options() -> Response:
        return Response(
            status_code=200,
            headers={
                "DAV": "1, 3, addressbook, calendar-access",
                "Allow": "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, REPORT",
            },
        )

    async def proppatch(request: Request, parts: list[str]) -> Response:
        user = signed_in(request)
        if user is None:
            return unauthorized()
        root = _parse(await request.body())
        ms = ET.Element(_tag(D, "multistatus"))
        resp = _el(ms, D, "response")
        _href(resp, request.url.path)
        stat = _el(resp, D, "propstat")
        prop = _el(stat, D, "prop")
        for p in [] if root is None else root.iter(_tag(D, "prop")):
            for child in p:
                ET.SubElement(prop, child.tag)
        _el(stat, D, "status", "HTTP/1.1 403 Forbidden")
        return _multistatus(ms)

    methods = ["OPTIONS", "GET", "HEAD", "PUT", "DELETE", "PROPFIND", "PROPPATCH", "REPORT",
               "MKCOL", "MKCALENDAR", "MOVE", "COPY", "POST"]  # fmt: skip

    async def handle(request: Request, path: str) -> Response:
        parts = split(path)
        method = request.method.upper()
        try:
            if method == "OPTIONS":
                return options()
            if method == "PROPFIND":
                return await propfind(request, parts)
            if method == "REPORT":
                return await report(request, parts)
            if method in ("GET", "HEAD"):
                if not parts:
                    user = signed_in(request)
                    if user is None:
                        return unauthorized()
                    return Response(f"{app_name} {backend.kind.upper()} for {user}.\n")
                return await get_item(request, parts, method == "HEAD")
            if method == "PUT":
                return await put_item(request, parts)
            if method == "DELETE":
                return await delete_item(request, parts)
            if method == "PROPPATCH":
                return await proppatch(request, parts)
            if signed_in(request) is None:
                return unauthorized()
            raise HTTPException(
                403, f"Make calendars and address books in {app_name} itself, not here."
            )
        except DavError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @r.api_route("/dav", methods=methods, include_in_schema=False)
    async def dav_root(request: Request) -> Response:
        return await handle(request, "")

    @r.api_route("/dav/{path:path}", methods=methods, include_in_schema=False)
    async def dav_any(request: Request, path: str) -> Response:
        return await handle(request, path)

    well_known = "/.well-known/carddav" if card else "/.well-known/caldav"

    @r.api_route(well_known, methods=methods, include_in_schema=False)
    async def discover(request: Request) -> Response:
        return Response(status_code=301, headers={"Location": "/dav/"})

    @r.api_route("/", methods=["PROPFIND"], include_in_schema=False)
    async def root_propfind(request: Request) -> Response:
        return await handle(request, "")

    return r
