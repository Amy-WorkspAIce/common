"""Backups and exports (AMY-63)."""

import io
import sqlite3
import tarfile
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from amy_common.backup import (
    MANIFEST,
    BackupError,
    apply_pending_restore,
    backup_router,
    safe_name,
    snapshot,
    sqlite_export,
    stage_restore,
)


def make_data(d):
    (d / "secrets").mkdir(parents=True)
    (d / "secrets" / "api_key").write_text("k")
    db = sqlite3.connect(d / "app.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE t (x)")
    db.execute("INSERT INTO t VALUES ('one')")
    db.commit()
    (d / "files").mkdir()
    (d / "files" / "a.txt").write_text("hello")
    (d / "models").mkdir()
    (d / "models" / "big.bin").write_bytes(b"0" * 1000)
    return db  # left open, with WAL data not checkpointed


def test_backup_and_restore_round_trip(tmp_path):
    data = tmp_path / "data"
    db = make_data(data)
    archive = snapshot(data, "tasks", "1.2.3", exclude=["models"])
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
    assert {"data/app.db", "data/secrets/api_key", "data/files/a.txt", MANIFEST} <= names
    assert not any("models" in n or n.endswith("-wal") for n in names)

    # The copy has the committed row even though it's still in the WAL file.
    db.execute("INSERT INTO t VALUES ('two')")
    db.commit()
    db.close()
    (data / "files" / "a.txt").write_text("changed")
    (data / "files" / "new.txt").write_text("after the backup")

    meta = stage_restore(data, archive, "tasks")
    assert meta["version"] == "1.2.3" and meta["files"] == 3
    assert apply_pending_restore(data, exclude=["models"])["app"] == "tasks"
    assert (data / "files" / "a.txt").read_text() == "hello"
    assert not (data / "files" / "new.txt").exists()
    rows = sqlite3.connect(data / "app.db").execute("SELECT x FROM t").fetchall()
    assert rows == [("one",)]
    assert (data / "models" / "big.bin").exists()  # excluded: untouched
    assert (data / ".restore-previous" / "files" / "new.txt").exists()  # the old data is kept
    assert apply_pending_restore(data) is None  # nothing pending any more
    archive.unlink()


def evil(tmp_path, name, app="tasks"):
    path = tmp_path / "evil.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        meta = f'{{"app": "{app}"}}'.encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(meta)
        tar.addfile(info, io.BytesIO(meta))
        info = tarfile.TarInfo(name)
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    return path


@pytest.mark.parametrize("name", ["../escape", "/etc/passwd", "data/../../x", "other/file"])
def test_restore_refuses_unsafe_archives(tmp_path, name):
    (tmp_path / "data").mkdir()
    with pytest.raises(BackupError):
        stage_restore(tmp_path / "data", evil(tmp_path, name), "tasks")
    assert not (tmp_path / "data" / ".restore-pending").exists()


def test_restore_refuses_another_apps_backup(tmp_path):
    (tmp_path / "data").mkdir()
    with pytest.raises(BackupError, match="docs"):
        stage_restore(tmp_path / "data", evil(tmp_path, "data/x", app="docs"), "tasks")


def test_router(tmp_path):
    data = tmp_path / "data"
    make_data(data).close()
    app = FastAPI()
    app.state.api_key = "main-key"
    files = [("notes/a.md", "# A"), ("notes/a.md", "# B"), ("../x", "no"), ("t.csv", b"1,2")]
    app.include_router(
        backup_router(data, "tasks", "1.0.0", exclude=["models"], exporter=lambda: files)
    )
    c = TestClient(app)
    auth = {"Authorization": "Bearer main-key"}
    paths = [("GET", "/api/backup"), ("POST", "/api/backup/restore"), ("GET", "/api/export")]
    for method, path in paths:
        assert c.request(method, path).status_code == 401
        assert c.request(method, path, headers={"Authorization": "Bearer nope"}).status_code == 401

    r = c.get("/api/backup", headers=auth)
    assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
    assert "tasks-1.0.0-" in r.headers["content-disposition"]
    staged = c.post("/api/backup/restore", headers=auth, content=r.content).json()
    assert staged["restart_needed"] and staged["backup"]["app"] == "tasks"
    assert c.post("/api/backup/restore", headers=auth, content=b"junk").status_code == 400

    z = zipfile.ZipFile(io.BytesIO(c.get("/api/export", headers=auth).content))
    assert sorted(z.namelist()) == ["notes/a (2).md", "notes/a.md", "t.csv"]
    assert z.read("notes/a (2).md") == b"# B"


def test_safe_name():
    assert safe_name("Q3 plan / draft: v2?") == "Q3 plan - draft- v2"
    assert safe_name("   ") == "untitled"


def test_sqlite_export_leaves_out_secrets(tmp_path):
    import json

    db = sqlite3.connect(tmp_path / "x.db")
    db.execute("CREATE TABLE users (id, username, password_hash)")
    db.execute("INSERT INTO users VALUES (1, 'alex', 'pbkdf2$...')")
    db.execute("CREATE TABLE webhooks (id, url, secret)")
    db.execute("CREATE TABLE sessions (token_hash)")
    db.execute("CREATE TABLE skipped (x)")
    db.execute("CREATE TABLE projects (key, name, author, api_key, keyboard)")
    db.execute("INSERT INTO projects VALUES ('AMY', 'Amy', 'alex', 'k', 1)")
    db.commit()
    db.close()
    files = dict(sqlite_export(tmp_path / "x.db", skip_tables=["skipped"]))
    assert set(files) == {"database/users.json", "database/webhooks.json", "database/projects.json"}
    assert json.loads(files["database/projects.json"]) == [
        {"key": "AMY", "name": "Amy", "author": "alex", "keyboard": 1}
    ]
    assert json.loads(files["database/users.json"]) == [{"id": 1, "username": "alex"}]
