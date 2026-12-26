"""Accounts for suite apps (ADR-0016): sign-in through the hub, sessions, service keys, the
hub's service accounts, and shares. Which items exist, and how roles pass from one to another
(a space's pages, a project's tasks), is each app's own business, built on top of this.

**Sign-in.** The hub's Open button hands the app a short-lived token, signed with a secret the
hub gave the app (the manifest's ``identity_env``), naming the hub account. ``sign_in`` checks
it (signature, audience, expiry, single use) and starts a session of the app's own.

**The API key** (the app's ``key_env``) is the service: Amy and scripts. It sees everything.

**Service keys** are bots with a name: made in the app (``<prefix>``) or pushed by the hub as
service accounts (``amy_`` keys, only their hash is stored). What they may use is given to them
as shares, like a person.

**Bot grants** (AMY-182, AMY-183): a hub service account's grant can name items by key (Tasks
projects, Docs spaces) even before they exist, and the hub says who sponsors the account (the
admin who made or approved it). A bot may create a named item only if its grant names it
(``bot_may_create``), and what a bot creates is shared with its sponsor as editor
(``share_bot_made``), so nothing a bot makes is invisible to the person it works for.

**Access tokens** (ADR-0017): Home calls an app's API for a person with a 5-minute token the
hub signs with the app's secret (``kind: "access"``). It can be used until it expires, starts
no session, and acts exactly as that person.

**Shares** give a person (or everyone signed in, ``*``) a role on an item: viewer or editor.

**Before accounts**, apps had one user. The first hub admin to sign in becomes the owner of
that data (``owner``); the app moves it over in its ``on_claim``.

The tables are the same as Tasks' own (v0.4), so an app can move onto this without migrating.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from contextvars import ContextVar
from dataclasses import dataclass

ROLES = ("viewer", "editor", "owner")
RANK = {None: 0, "guest": 1, "viewer": 2, "editor": 3, "owner": 4}
EVERYONE = "*"
SESSION_DAYS = 30
TOKEN_LEEWAY = 30
ACCESS_MAX = 600
USERNAME = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
RESERVED = ("me", "everyone", "all", "amy")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    hub_id TEXT,
    role TEXT NOT NULL DEFAULT 'member',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS used_tokens (
    jti TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
    item_type TEXT NOT NULL,
    item_id TEXT NOT NULL,
    username TEXT NOT NULL COLLATE NOCASE,
    role TEXT NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL,
    PRIMARY KEY (item_type, item_id, username)
);
CREATE INDEX IF NOT EXISTS shares_by_user ON shares(username, item_type);
CREATE TABLE IF NOT EXISTS service_keys (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    key_hash TEXT NOT NULL,
    hint TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_used_at REAL
);
CREATE TABLE IF NOT EXISTS service_key_scopes (
    key_id TEXT PRIMARY KEY,
    scopes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_grants (
    name TEXT PRIMARY KEY COLLATE NOCASE,
    sponsor TEXT,
    items TEXT NOT NULL DEFAULT '[]',
    role TEXT NOT NULL DEFAULT 'viewer'
);
CREATE TABLE IF NOT EXISTS identity_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class AccessError(ValueError):
    """A missing sign-in (401), something you can't see (404) or can't change (403), or a bad
    request (400)."""

    def __init__(self, message: str, status: int = 403):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Actor:
    username: str
    role: str = "member"
    scopes: frozenset[str] | None = None

    @property
    def service(self) -> bool:
        return self.role == "service"

    @property
    def admin(self) -> bool:
        return self.role in ("admin", "service")

    @property
    def bot(self) -> bool:
        return self.role == "bot"


SERVICE = Actor("you", "service")
_actor: ContextVar[Actor] = ContextVar("amy_actor", default=SERVICE)


def current() -> Actor:
    """Who the current request acts for (the service outside requests: loops, tools)."""
    return _actor.get()


def use(actor: Actor):
    return _actor.set(actor)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_token(secret: str, claims: dict) -> str:
    """The hub's side, here for tests: ``<payload>.<signature>``, both base64url."""
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(sig)}"


def key_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def better(*roles: str | None) -> str | None:
    """The strongest of some roles."""
    return max(roles, key=RANK.get, default=None)


class Identity:
    """``connect`` is the app's database connection context manager (sqlite3, rows by name).

    ``app_name`` goes into messages ("Open Docs from the hub again"); ``session_prefix`` and
    ``key_prefix`` mark the app's own session tokens and service keys (``dcs_``, ``dsk_``)."""

    def __init__(
        self,
        connect: Callable[[], AbstractContextManager],
        hub_secret: str | None,
        app_id: str,
        app_name: str,
        session_prefix: str,
        key_prefix: str,
    ) -> None:
        self.connect = connect
        self.secret = hub_secret or None
        self.app_id = app_id
        self.app_name = app_name
        self.session_prefix = session_prefix
        self.key_prefix = key_prefix
        with connect() as conn:
            conn.executescript(SCHEMA)

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        with self.connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM identity_meta WHERE key = ?", (key,))
        return row["value"] if row else None

    def set_meta(self, key: str, value: str | None) -> None:
        with self.connect() as conn:
            if value is None:
                conn.execute("DELETE FROM identity_meta WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO identity_meta VALUES (?, ?) ON CONFLICT(key) "
                    "DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    @property
    def accounts(self) -> bool:
        """Whether sign-in through the hub is set up (the hub passed a secret)."""
        return self.secret is not None

    def owner(self) -> str | None:
        """The account that claimed the data from before accounts (the main user)."""
        return self.meta("owner")

    def me(self, actor: Actor | None = None) -> str:
        """The username "me" means: the signed-in person, or for the service the owner."""
        actor = actor or current()
        if actor.service:
            return self.owner() or "me"
        return actor.username

    def same(self, a: str | None, b: str | None) -> bool:
        return bool(a) and bool(b) and a.lower() == b.lower()

    def is_user(self, name: str | None) -> bool:
        return (
            bool(name)
            and self._one("SELECT 1 AS x FROM users WHERE username = ?", (name,)) is not None
        )

    def users(self) -> list[dict]:
        return self._rows(
            "SELECT username, role, last_seen FROM users ORDER BY username COLLATE NOCASE"
        )

    def user(self, name: str) -> Actor | None:
        row = self._one("SELECT username, role FROM users WHERE username = ?", (name,))
        return Actor(row["username"], row["role"]) if row else None

    def verify(self, token: str, kind: str = "sign-in") -> dict:
        """Check a hub token of ``kind`` (a sign-in link, or an event such as
        ``account-deleted``): signature, audience, expiry and single use."""
        again = f"Open {self.app_name} from the hub again."
        if not self.secret:
            raise AccessError(
                f"Sign-in through the hub isn't set up: update {self.app_name} from the hub.", 400
            )
        try:
            payload, sig = (token or "").strip().split(".")
            want = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).digest()
            if not hmac.compare_digest(want, _unb64(sig)):
                raise ValueError("bad signature")
            claims = json.loads(_unb64(payload))
        except (ValueError, TypeError) as exc:
            raise AccessError(f"That sign-in link isn't valid. {again}", 401) from exc
        now = time.time()
        if claims.get("aud") != self.app_id:
            raise AccessError("That sign-in link is for another app.", 401)
        if not isinstance(claims.get("exp"), int | float) or claims["exp"] + TOKEN_LEEWAY < now:
            raise AccessError(f"That sign-in link has expired. {again}", 401)
        if not USERNAME.match(str(claims.get("name") or "")):
            raise AccessError("That sign-in link has no valid account name.", 401)
        if claims.get("kind", "sign-in") != kind:
            raise AccessError(
                "That isn't a sign-in link."
                if kind == "sign-in"
                else f"That isn't a {kind} event.",
                401,
            )
        jti = str(claims.get("jti") or "")
        if not jti:
            raise AccessError("That sign-in link isn't valid.", 401)
        with self.connect() as conn:
            conn.execute("DELETE FROM used_tokens WHERE expires_at < ?", (now,))
            if conn.execute("SELECT 1 FROM used_tokens WHERE jti = ?", (jti,)).fetchone():
                raise AccessError(f"That sign-in link was already used. {again}", 401)
            conn.execute(
                "INSERT INTO used_tokens VALUES (?, ?)", (jti, claims["exp"] + TOKEN_LEEWAY + 60)
            )
        return claims

    def sign_in(self, token: str) -> tuple[str, Actor, bool]:
        """Exchange a hub token for a session: (session token, actor, whether this person
        just became the owner of the data from before accounts)."""
        claims = self.verify(token)
        name = claims["name"]
        role = "admin" if claims.get("role") == "admin" else "member"
        now = time.time()
        with self.connect() as conn:
            bot = conn.execute(
                "SELECT 1 FROM users WHERE username = ? AND role = 'bot'", (name,)
            ).fetchone()
            if bot:
                raise AccessError(f"{name} is a bot's name here; ask an admin to rename it.", 409)
            conn.execute(
                "INSERT INTO users (username, hub_id, role, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO UPDATE SET "
                "hub_id = excluded.hub_id, role = excluded.role, last_seen = excluded.last_seen",
                (name, str(claims.get("sub") or ""), role, now, now),
            )
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            session = self.session_prefix + secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                (key_hash(session), name, role, now, now + SESSION_DAYS * 86400),
            )
        claimed = False
        if role == "admin" and self.owner() is None:
            self.set_meta("owner", name)
            claimed = True
        return session, Actor(name, role), claimed

    def forget_person(self, name: str) -> None:
        """The hub deleted this account: end their sessions and drop them and their shares here.
        What they made is the app's to handle (``People.router(on_deleted=...)``)."""
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE username = ?", (name,))
            conn.execute("DELETE FROM shares WHERE username = ?", (name,))
            conn.execute("DELETE FROM users WHERE username = ? AND role != 'bot'", (name,))

    def account_changed(self, name: str, role: str, sign_out: bool = False) -> None:
        """The hub changed this account (AMY-199): sessions already open here run with the new
        role from their next request, and ``sign_out`` (a password reset) ends them."""
        role = "admin" if role == "admin" else "member"
        with self.connect() as conn:
            if sign_out:
                conn.execute("DELETE FROM sessions WHERE username = ?", (name,))
            else:
                conn.execute("UPDATE sessions SET role = ? WHERE username = ?", (role, name))
            conn.execute(
                "UPDATE users SET role = ? WHERE username = ? AND role != 'bot'", (role, name)
            )

    def session(self, token: str) -> Actor | None:
        row = self._one(
            "SELECT username, role FROM sessions WHERE token_hash = ? AND expires_at > ?",
            (key_hash(token), time.time()),
        )
        return Actor(row["username"], row["role"]) if row else None

    def sign_out(self, token: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (key_hash(token),))

    def access(self, token: str) -> Actor | None:
        """The person an access token from the hub stands for (ADR-0017), or None."""
        if not self.secret or token.count(".") != 1:
            return None
        try:
            payload, sig = token.split(".")
            want = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).digest()
            if not hmac.compare_digest(want, _unb64(sig)):
                return None
            claims = json.loads(_unb64(payload))
        except (ValueError, TypeError):
            return None
        now = time.time()
        exp, iat = claims.get("exp"), claims.get("iat")
        if (
            claims.get("kind") != "access"
            or claims.get("aud") != self.app_id
            or not isinstance(exp, int | float)
            or not isinstance(iat, int | float)
            or exp + TOKEN_LEEWAY < now
            or exp - iat > ACCESS_MAX
            or not USERNAME.match(str(claims.get("name") or ""))
        ):
            return None
        name = claims["name"]
        role = "admin" if claims.get("role") == "admin" else "member"
        with self.connect() as conn:
            if conn.execute(
                "SELECT 1 FROM users WHERE username = ? AND role = 'bot'", (name,)
            ).fetchone():
                return None
            conn.execute(
                "INSERT INTO users (username, hub_id, role, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO UPDATE SET "
                "role = excluded.role, last_seen = excluded.last_seen",
                (name, str(claims.get("sub") or ""), role, now, now),
            )
        return Actor(name, role)

    def actor_for(self, token: str, api_key: str) -> Actor | None:
        """Who a bearer token is: the service (the API key), a session, a bot, or a person
        through an access token from the hub."""
        if not token:
            return None
        if hmac.compare_digest(token.encode(), api_key.encode()):
            return SERVICE
        if token.startswith(self.session_prefix):
            return self.session(token)
        if token.startswith((self.key_prefix, "amy_")):
            return self.service_key(token)
        return self.access(token)

    def service_key(self, token: str) -> Actor | None:
        """The bot a service key acts as, or None."""
        row = self._one(
            "SELECT k.id, k.name, k.last_used_at, s.scopes FROM service_keys k LEFT JOIN "
            "service_key_scopes s ON s.key_id = k.id WHERE k.key_hash = ?",
            (key_hash(token),),
        )
        if row is None:
            return None
        now = time.time()
        if not row["last_used_at"] or now - row["last_used_at"] > 60:
            with self.connect() as conn:
                conn.execute(
                    "UPDATE service_keys SET last_used_at = ? WHERE id = ?", (now, row["id"])
                )
        return Actor(row["name"], "bot", frozenset(json.loads(row["scopes"] or "[]")))

    def scopes_of(self, key_id: str) -> list[str] | None:
        """A service key's scopes, or None if it has no list yet (it may then do nothing)."""
        row = self._one("SELECT scopes FROM service_key_scopes WHERE key_id = ?", (key_id,))
        return json.loads(row["scopes"]) if row else None

    def set_scopes(self, key_id: str, scopes: list[str] | None) -> None:
        with self.connect() as conn:
            if scopes is None:
                conn.execute("DELETE FROM service_key_scopes WHERE key_id = ?", (key_id,))
            else:
                conn.execute(
                    "INSERT INTO service_key_scopes VALUES (?, ?) ON CONFLICT(key_id) "
                    "DO UPDATE SET scopes = excluded.scopes",
                    (key_id, json.dumps(sorted(set(scopes)))),
                )

    def service_keys(self) -> list[dict]:
        keys = self._rows(
            "SELECT id, name, hint, created_by, created_at, last_used_at, "
            "created_by = 'hub' AS from_hub FROM service_keys ORDER BY name COLLATE NOCASE"
        )
        for k in keys:
            k["from_hub"] = bool(k["from_hub"])
            k["scopes"] = self.scopes_of(k["id"])
        return keys

    def service_key_row(self, key_id: str) -> dict:
        row = self._one("SELECT * FROM service_keys WHERE id = ?", (key_id,))
        if row is None:
            raise AccessError("No such service key.", 404)
        return row

    def _free_bot_name(self, name: str, taken_status: int = 400) -> str:
        name = (name or "").strip().lstrip("@")
        if not USERNAME.match(name) or name.lower() in RESERVED:
            raise AccessError("Name the bot with 2-32 letters, digits, . _ - (not me or amy).", 400)
        if self.is_user(name) or self._one(
            "SELECT 1 AS x FROM service_keys WHERE name = ?", (name,)
        ):
            raise AccessError(
                f"{name} is already a person or a bot in {self.app_name}; pick another name.",
                taken_status,
            )
        return name

    def create_service_key(self, name: str, by: str) -> tuple[str, dict]:
        """A new bot. Returns (its key, shown once; its row). Give it access with shares."""
        name = self._free_bot_name(name)
        key, now = self.key_prefix + secrets.token_urlsafe(32), time.time()
        key_id = secrets.token_hex(8)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO service_keys VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (key_id, name, key_hash(key), key[-4:], by, now),
            )
            conn.execute(
                "INSERT INTO users (username, hub_id, role, first_seen, last_seen) "
                "VALUES (?, '', 'bot', ?, ?)",
                (name, now, now),
            )
        return key, self.service_key_row(key_id)

    def put_hub_account(self, hub_id: str, name: str, hashed: str) -> dict:
        """Add or update a service account pushed by the hub (its id is ``hub-<id>``)."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", hub_id or ""):
            raise AccessError("Bad account id.", 400)
        if not re.fullmatch(r"[0-9a-f]{64}", hashed or ""):
            raise AccessError("key_hash is the key's SHA-256 in hex.", 400)
        key_id, now = f"hub-{hub_id}", time.time()
        existing = self._one("SELECT * FROM service_keys WHERE id = ?", (key_id,))
        if existing:
            if not self.same(existing["name"], (name or "").strip()):
                raise AccessError("Service accounts can't be renamed; make a new one.", 409)
            with self.connect() as conn:
                conn.execute("UPDATE service_keys SET key_hash = ? WHERE id = ?", (hashed, key_id))
        else:
            name = self._free_bot_name(name, 409)
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO service_keys VALUES (?, ?, ?, 'hub', 'hub', ?, NULL)",
                    (key_id, name, hashed, now),
                )
                conn.execute(
                    "INSERT INTO users (username, hub_id, role, first_seen, last_seen) "
                    "VALUES (?, '', 'bot', ?, ?)",
                    (name, now, now),
                )
        return self.service_key_row(key_id)

    def rotate_service_key(self, key_id: str) -> str:
        """A new key for the same bot; the old one stops working at once."""
        if self.service_key_row(key_id)["created_by"] == "hub":
            raise AccessError("This account is managed in the hub: rotate its key there.", 400)
        key = self.key_prefix + secrets.token_urlsafe(32)
        with self.connect() as conn:
            conn.execute(
                "UPDATE service_keys SET key_hash = ?, hint = ? WHERE id = ?",
                (key_hash(key), key[-4:], key_id),
            )
        return key

    def revoke_service_key(self, key_id: str, from_hub: bool = False) -> None:
        """Delete the key and everything shared with its bot. What it did stays in history."""
        row = self.service_key_row(key_id)
        if row["created_by"] == "hub" and not from_hub:
            raise AccessError("This account is managed in the hub: revoke it there.", 400)
        with self.connect() as conn:
            conn.execute("DELETE FROM service_keys WHERE id = ?", (key_id,))
            conn.execute("DELETE FROM service_key_scopes WHERE key_id = ?", (key_id,))
            conn.execute("DELETE FROM shares WHERE username = ?", (row["name"],))
            conn.execute("DELETE FROM bot_grants WHERE name = ?", (row["name"],))
            conn.execute("DELETE FROM users WHERE username = ? AND role = 'bot'", (row["name"],))

    def set_bot_grant(
        self, name: str, items: list[str] | None, role: str, sponsor: str | None
    ) -> None:
        """What the hub granted a bot: item keys (None keeps the ones it had), the role on
        them, and its sponsor (None keeps the one it had)."""
        old = self.bot_grant(name) or {"items": [], "sponsor": None}
        keys = old["items"] if items is None else sorted({str(k).strip().upper() for k in items})
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO bot_grants VALUES (?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
                "sponsor = excluded.sponsor, items = excluded.items, role = excluded.role",
                (name, sponsor or old["sponsor"], json.dumps([k for k in keys if k]), role),
            )

    def bot_grant(self, name: str) -> dict | None:
        row = self._one("SELECT * FROM bot_grants WHERE name = ?", (name,))
        return row and row | {"items": json.loads(row["items"])}

    def sponsor_of(self, name: str) -> str | None:
        """The person a bot works for: its hub sponsor if known, else the install's owner."""
        grant = self.bot_grant(name) or {}
        sponsor = grant.get("sponsor")
        return sponsor if sponsor and not self.same(sponsor, name) else self.owner()

    def missing_note(self, name: str, key: str, noun: str, role: str,
                     scopes: list[str] | None = None, write: str | None = None) -> str:  # fmt: skip
        """The note the hub shows for a granted item that doesn't exist yet (AMY-249): whether
        the bot may make it, and what it still lacks if not."""
        where = f"No {noun} {key} in {self.app_name} yet"
        if role != "editor":
            return (f"{where}: as viewer, {name} can't make it. Make it editor on {key}, or "
                    f"make {key} yourself and {name} gets viewer on it")  # fmt: skip
        if write and scopes is not None and write not in scopes:
            return f"{where}: {name} may make it once it also has {write}"
        return f"{where}: {name} may make it, and only it ({name} is then its editor)"

    def bots_granted(self, key: str) -> list[tuple[str, str]]:
        """Bots whose grant names this key: [(name, role)]."""
        key = (key or "").strip().upper()
        return [
            (r["name"], r["role"])
            for r in self._rows("SELECT * FROM bot_grants")
            if key in json.loads(r["items"])
        ]

    def bot_may_create(self, actor: Actor, key: str, noun: str, admin: str | None = None) -> None:
        """Refuse (403) a bot creating a named item its grant doesn't name (AMY-249). With
        ``admin`` (the app's manage scope, e.g. ``projects:admin``): a bot without it may still
        make an item its grant names, if the grant makes it an editor there. The caller has
        already refused a key that exists, so this never hands over someone else's item."""
        if not actor.bot:
            return
        key = (key or "").strip().upper()
        grant = self.bot_grant(actor.username) or {}
        if key in (grant.get("items") or []):
            if admin is None or (actor.scopes and admin in actor.scopes):
                return
            if grant.get("role") == "editor":
                return
            raise AccessError(
                f"{actor.username} can't make {noun} {key}: its {self.app_name} grant gives it "
                f"viewer on {key}. Ask an admin to make it editor on {key} in the hub (Service "
                f"accounts), or to make {key} and keep {actor.username} as viewer.",
                403,
            )
        raise AccessError(
            f"{actor.username} can't make {noun} {key}: its {self.app_name} grant doesn't name "
            f"it. Ask an admin to add {key} to its {self.app_name} grant in the hub (Service "
            f"accounts), e.g. {self.app_id}:{key}:editor.",
            403,
        )

    def share_bot_made(
        self, item_type: str, item_id: str, actor: Actor, owner: str | None = None
    ) -> str | None:
        """Share something a bot made with the person it works for, as editor. Returns who
        it was shared with (None for people, or when there is nobody to share with)."""
        if not actor.bot:
            return None
        sponsor = self.sponsor_of(actor.username)
        if not sponsor or self.same(sponsor, owner or actor.username):
            return None
        self.set_share(item_type, item_id, sponsor, "editor", actor.username, owner=owner)
        return sponsor

    def remove_hub_account(self, hub_id: str) -> None:
        if self._one("SELECT 1 AS x FROM service_keys WHERE id = ?", (f"hub-{hub_id}",)):
            self.revoke_service_key(f"hub-{hub_id}", from_hub=True)

    def shared_role(self, item_type: str, item_id: str, username: str) -> str | None:
        """The role shared with this person (or everyone) on one item."""
        rows = self._rows(
            "SELECT role FROM shares WHERE item_type = ? AND item_id = ? AND username IN (?, ?)",
            (item_type, item_id, username, EVERYONE),
        )
        return better(*(r["role"] for r in rows))

    def shared_ids(self, item_type: str, username: str) -> dict[str, str]:
        """Item id -> role, for the items of a type shared with this person (or everyone)."""
        out: dict[str, str] = {}
        for r in self._rows(
            "SELECT item_id, role FROM shares WHERE item_type = ? AND username IN (?, ?)",
            (item_type, username, EVERYONE),
        ):
            out[r["item_id"]] = better(out.get(r["item_id"]), r["role"])
        return out

    def shares(self, item_type: str, item_id: str) -> list[dict]:
        return self._rows(
            "SELECT username, role, created_at, created_by FROM shares WHERE item_type = ? "
            "AND item_id = ? ORDER BY username = '*' DESC, username COLLATE NOCASE",
            (item_type, item_id),
        )

    def shared_with(self, username: str) -> list[dict]:
        """Shares that name this person or everyone, newest first."""
        return self._rows(
            "SELECT item_type, item_id, role, created_by, created_at FROM shares "
            "WHERE username IN (?, ?) ORDER BY created_at DESC",
            (username, EVERYONE),
        )

    def set_share(
        self,
        item_type: str,
        item_id: str,
        username: str,
        role: str | None,
        by: str,
        owner: str | None = None,
    ) -> list[dict]:
        """Share an item with someone (or everyone: "*", "everyone") as viewer or editor;
        role None stops sharing. Who may share is the app's check, before calling this."""
        username = (username or "").strip().lstrip("@")
        if username.lower() in ("everyone", "all"):
            username = EVERYONE
        if username != EVERYONE and not USERNAME.match(username):
            raise AccessError(
                "Share with a hub username (2-32 letters, digits, . _ -) or everyone.", 400
            )
        if self.same(owner, username):
            raise AccessError(f"{username} owns it already.", 400)
        if role is not None and role not in ("viewer", "editor"):
            raise AccessError("The role is viewer or editor.", 400)
        with self.connect() as conn:
            if role is None:
                conn.execute(
                    "DELETE FROM shares WHERE item_type = ? AND item_id = ? AND username = ?",
                    (item_type, item_id, username),
                )
            else:
                conn.execute(
                    "INSERT INTO shares VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(item_type, "
                    "item_id, username) DO UPDATE SET role = excluded.role",
                    (item_type, item_id, username, role, time.time(), by),
                )
        return self.shares(item_type, item_id)

    def forget_item(self, item_type: str, item_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM shares WHERE item_type = ? AND item_id = ?", (item_type, item_id)
            )

    def bot_items(self, item_type: str, name: str) -> dict[str, str]:
        """What a bot was given: item id -> role."""
        return {
            r["item_id"]: r["role"]
            for r in self._rows(
                "SELECT item_id, role FROM shares WHERE item_type = ? AND username = ?",
                (item_type, name),
            )
        }
