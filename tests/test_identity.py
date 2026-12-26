import sqlite3
import time
from contextlib import contextmanager

import pytest

from amy_common.identity import (
    EVERYONE,
    SERVICE,
    AccessError,
    Actor,
    Identity,
    better,
    key_hash,
    sign_token,
)

SECRET = "s3cret"  # noqa: S105


@pytest.fixture
def ident(tmp_path):
    path = tmp_path / "app.db"

    @contextmanager
    def connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    return Identity(connect, SECRET, "docs", "Docs", "dcs_", "dsk_")


def token(name="alex", role="admin", jti="j1", aud="docs", exp=None, secret=SECRET):
    claims = {"name": name, "role": role, "jti": jti, "aud": aud, "sub": "h1",
              "exp": exp if exp is not None else time.time() + 60}  # fmt: skip
    return sign_token(secret, claims)


def test_sign_in_and_owner(ident):
    session, actor, claimed = ident.sign_in(token())
    assert session.startswith("dcs_") and actor == Actor("alex", "admin") and claimed
    assert ident.owner() == "alex"
    assert ident.session(session) == actor
    assert ident.actor_for(session, "api") == actor
    assert ident.actor_for("api", "api") == SERVICE
    assert ident.me(SERVICE) == "alex"
    _, _, claimed = ident.sign_in(token("sam", jti="j2"))
    assert not claimed and ident.owner() == "alex"
    ident.sign_out(session)
    assert ident.session(session) is None


@pytest.mark.parametrize("bad, words", [
    ({"secret": "other"}, "isn't valid"),
    ({"aud": "tasks"}, "another app"),
    ({"exp": 1}, "expired"),
    ({"name": "x"}, "no valid account name"),
])  # fmt: skip
def test_bad_tokens(ident, bad, words):
    with pytest.raises(AccessError, match=words):
        ident.sign_in(token(**bad))


def test_token_single_use(ident):
    t = token()
    ident.sign_in(t)
    with pytest.raises(AccessError, match="already used"):
        ident.sign_in(t)


def test_no_secret(tmp_path, ident):
    ident.secret = None
    with pytest.raises(AccessError) as exc:
        ident.sign_in(token())
    assert exc.value.status == 400


def test_service_keys(ident):
    key, row = ident.create_service_key("ci-bot", "alex")
    assert key.startswith("dsk_") and row["hint"] == key[-4:]
    assert ident.actor_for(key, "api") == Actor("ci-bot", "bot", frozenset())
    with pytest.raises(AccessError, match="already"):
        ident.create_service_key("CI-bot", "alex")
    with pytest.raises(AccessError):
        ident.create_service_key("amy", "alex")
    ident.set_share("space", "s1", "ci-bot", "viewer", "alex")
    assert ident.bot_items("space", "ci-bot") == {"s1": "viewer"}
    new = ident.rotate_service_key(row["id"])
    assert ident.service_key(key) is None and ident.service_key(new).username == "ci-bot"
    ident.revoke_service_key(row["id"])
    assert ident.service_key(new) is None and ident.bot_items("space", "ci-bot") == {}
    assert not ident.is_user("ci-bot")


def test_hub_accounts(ident):
    key = "amy_" + "x" * 40
    ident.put_hub_account("a1", "claude", key_hash(key))
    assert ident.actor_for(key, "api") == Actor("claude", "bot", frozenset())
    with pytest.raises(AccessError, match="renamed"):
        ident.put_hub_account("a1", "other", key_hash(key))
    with pytest.raises(AccessError, match="managed in the hub"):
        ident.revoke_service_key("hub-a1")
    ident.remove_hub_account("a1")
    assert ident.service_key(key) is None
    ident.put_hub_account("a2", "robo", key_hash(key))
    with pytest.raises(AccessError, match="bot"):
        ident.sign_in(token("robo"))


def test_shares(ident):
    ident.set_share("doc", "d1", "sam", "viewer", "alex", owner="alex")
    ident.set_share("doc", "d1", "everyone", "editor", "alex", owner="alex")
    assert ident.shared_role("doc", "d1", "sam") == "editor"
    assert ident.shared_role("doc", "d1", "kim") == "editor"
    assert [s["username"] for s in ident.shares("doc", "d1")] == [EVERYONE, "sam"]
    assert ident.shared_ids("doc", "sam") == {"d1": "editor"}
    with pytest.raises(AccessError, match="owns it"):
        ident.set_share("doc", "d1", "Alex", "viewer", "alex", owner="alex")
    with pytest.raises(AccessError, match="viewer or editor"):
        ident.set_share("doc", "d1", "kim", "owner", "alex")
    ident.set_share("doc", "d1", "sam", None, "alex")
    ident.forget_item("doc", "d1")
    assert ident.shares("doc", "d1") == []
    assert better(None, "viewer", "editor") == "editor"


def access_token(name="sam", role="member", aud="docs", life=300, kind="access", secret=SECRET):
    now = int(time.time())
    claims = {"v": 1, "kind": kind, "aud": aud, "sub": "u1", "name": name, "role": role,
              "iat": now, "exp": now + life}  # fmt: skip
    return sign_token(secret, claims)


def test_access_tokens(ident):
    actor = ident.actor_for(access_token(), "api-key")
    assert actor == Actor("sam", "member")
    again = ident.actor_for(access_token(), "api-key")
    assert again == actor and ident.is_user("sam")
    for bad in [access_token(aud="tasks"), access_token(life=-100), access_token(life=3600),
                access_token(kind="sign-in"), access_token(secret="other"),  # noqa: S106
                access_token(name="x")]:  # fmt: skip
        assert ident.actor_for(bad, "api-key") is None
    with pytest.raises(AccessError):
        ident.sign_in(access_token())
    assert ident.actor_for(token(name="kim", jti="j9"), "api-key") is None


def test_bot_creates_only_what_its_grant_names_amy_182(ident):
    key = "amy_" + "k" * 40
    ident.put_hub_account("a1", "storybook", key_hash(key))
    bot = Actor("storybook", "bot")
    with pytest.raises(AccessError) as err:
        ident.bot_may_create(bot, "SBE", "space")
    assert err.value.status == 403
    assert "docs:SBE:editor" in str(err.value)
    ident.set_bot_grant("storybook", ["sbe"], "editor", "alex")
    ident.bot_may_create(bot, "SBE", "space")
    ident.bot_may_create(Actor("alex", "admin"), "ANY", "space")
    assert ident.bots_granted("sbe") == [("storybook", "editor")]
    ident.set_bot_grant("storybook", None, "editor", None)
    assert ident.bot_grant("storybook")["items"] == ["SBE"]
    assert ident.bot_grant("storybook")["sponsor"] == "alex"


def test_what_a_bot_makes_is_shared_with_its_sponsor_amy_183(ident):
    ident.sign_in(token("owner1"))
    key = "amy_" + "k" * 40
    ident.put_hub_account("a1", "storybook", key_hash(key))
    bot = Actor("storybook", "bot")
    assert ident.share_bot_made("space", "s1", bot) == "owner1"
    ident.set_bot_grant("storybook", ["SBE"], "editor", "alex")
    assert ident.share_bot_made("space", "s2", bot) == "alex"
    assert ident.shared_role("space", "s2", "alex") == "editor"
    assert ident.share_bot_made("space", "s3", Actor("alex", "admin")) is None
    ident.remove_hub_account("a1")
    assert ident.bot_grant("storybook") is None


def test_amy_249_a_granted_editor_makes_its_item_without_admin(ident):
    key = "amy_" + "q" * 40
    ident.put_hub_account("g1", "ggnext", key_hash(key))
    ident.set_bot_grant("ggnext", ["GGN"], "editor", "alex")
    writer = Actor("ggnext", "bot", frozenset({"tasks:write"}))
    ident.bot_may_create(writer, "ggn", "project", admin="projects:admin")
    with pytest.raises(AccessError) as other:
        ident.bot_may_create(writer, "WEB", "project", admin="projects:admin")
    assert other.value.status == 403 and "doesn't name" in str(other.value)
    ident.set_bot_grant("ggnext", ["GGN"], "viewer", None)
    with pytest.raises(AccessError) as viewer:
        ident.bot_may_create(writer, "GGN", "project", admin="projects:admin")
    assert "viewer" in str(viewer.value)
    admin = Actor("ggnext", "bot", frozenset({"projects:admin"}))
    ident.bot_may_create(admin, "GGN", "project", admin="projects:admin")
    assert "may make it, and only it" in ident.missing_note("ggnext", "GGN", "project", "editor")
    assert "can't make it" in ident.missing_note("ggnext", "GGN", "project", "viewer")
    assert "tasks:write" in ident.missing_note(
        "ggnext", "GGN", "project", "editor", ["tasks:read"], "tasks:write"
    )
